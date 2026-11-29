mod docker_adapter;
mod routes;
mod wasm_adapter;

use axum::{
    extract::State,
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use docker_adapter::DockerAdapter;
use routes::{load_routes, Backend, RouteTable, TenantRoute};
use serde::{Deserialize, Serialize};
use std::{net::SocketAddr, sync::{Arc, RwLock}, time::Instant};
use wasm_adapter::WasmAdapter;

#[derive(Clone)]
struct AppState {
    routes: Arc<RwLock<RouteTable>>,
    worker_bindings: Arc<RwLock<
        std::collections::HashMap<String, usize>
    >>,

    wasm_models: Arc<std::collections::HashMap<String, WasmAdapter>>,
    docker: DockerAdapter,
}

#[derive(Debug, Deserialize)]
struct InferenceRequest {
    request_id: String,
    tenant_id: u64,
    model: String,
    features: Vec<f32>,
}

#[derive(Debug, Serialize)]
struct InferenceResponse {
    request_id: String,
    tenant_id: u64,
    model: String,
    backend: &'static str,
    worker_id: Option<usize>,
    prediction: i32,
    inference_time_ns: u128,
    execution_time_ns: u128,
    request_total_ns: u128,
    adapter_roundtrip_ns: Option<u128>,
}

#[derive(Debug, Serialize)]
struct ErrorResponse {
    error: &'static str,
    request_id: Option<String>,
    tenant_id: Option<u64>,
}

async fn noop() -> StatusCode {
    StatusCode::NO_CONTENT
}

async fn health() -> &'static str {
    "ok"
}


#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct AdmissionRoute {
    tenant_id: u64,
    route: TenantRoute,
}

#[derive(Debug, Serialize)]
struct AdmissionResponse {
    tenant_id: u64,
    backend: &'static str,
    model: String,
    cached: bool,
}

async fn register_admitted_route(
    State(state): State<AppState>,
    Json(request): Json<AdmissionRoute>,
) -> Result<Json<AdmissionResponse>, StatusCode> {

    let route = request.route;

    if !matches!(
        route.backend,
        Backend::Wasmtime | Backend::Docker
    ) {
        return Err(StatusCode::BAD_REQUEST);
    }

    match route.backend {
        Backend::Wasmtime => {
            if route.url.is_some()
                || !state.wasm_models.contains_key(&route.model)
            {
                return Err(StatusCode::SERVICE_UNAVAILABLE);
            }
        }

        Backend::Docker => {
            let url = route.url.as_deref()
                .ok_or(StatusCode::BAD_REQUEST)?;

            if !url.starts_with("http://127.0.0.1:")
                && !url.starts_with("http://localhost:")
            {
                return Err(StatusCode::BAD_REQUEST);
            }
        }

        Backend::Native => {
            return Err(StatusCode::BAD_REQUEST);
        }
    }

    let key = request.tenant_id.to_string();

    let mut routes = state.routes.write()
        .expect("route lock poisoned");

    if routes.contains_key(&key) {
        return Err(StatusCode::CONFLICT);
    }

    let backend = match route.backend {
        Backend::Wasmtime => "wasmtime",
        Backend::Docker => "docker",
        Backend::Native => unreachable!(),
    };

    let model = route.model.clone();

    // Allocate an independent worker before publishing
    // the admitted tenant route.
    if route.backend == Backend::Wasmtime {

        let adapter = state.wasm_models
            .get(&model)
            .ok_or(StatusCode::SERVICE_UNAVAILABLE)?;

        let mut bindings = state.worker_bindings
            .write()
            .map_err(|_| StatusCode::INTERNAL_SERVER_ERROR)?;

        let worker_index = adapter
            .allocate_worker()
            .map_err(|_| StatusCode::SERVICE_UNAVAILABLE)?;

        bindings.insert(
            key.clone(),
            worker_index
        );
    }

    routes.insert(key, route);

    Ok(Json(AdmissionResponse {
        tenant_id: request.tenant_id,
        backend,
        model,
        cached: true,
    }))
}

async fn infer(
    State(state): State<AppState>,
    Json(request): Json<InferenceRequest>,
) -> Result<Json<InferenceResponse>, (StatusCode, Json<ErrorResponse>)> {
    let request_start = Instant::now();
    let request_id = Some(request.request_id.clone());
    let tenant_id = Some(request.tenant_id);

    if request.request_id.trim().is_empty()
        || request.model.trim().is_empty()
        || request.features.is_empty()
        || request.features.iter().any(|x| !x.is_finite())
    {
        return Err((
            StatusCode::BAD_REQUEST,
            Json(ErrorResponse {
                error: "invalid_inference_request",
                request_id,
                tenant_id,
            }),
        ));
    }

    let tenant_key = request.tenant_id.to_string();

    let route = state.routes.read()
        .expect("route lock poisoned")
        .get(&tenant_key)
        .cloned()
        .ok_or_else(|| {
        (
            StatusCode::NOT_FOUND,
            Json(ErrorResponse {
                error: "tenant_not_admitted",
                request_id: Some(request.request_id.clone()),
                tenant_id,
            }),
        )
    })?;

    if request.model != route.model {
        return Err((
            StatusCode::BAD_REQUEST,
            Json(ErrorResponse {
                error: "model_route_mismatch",
                request_id: Some(request.request_id),
                tenant_id,
            }),
        ));
    }

    if matches!(route.backend, Backend::Docker | Backend::Native) {
        let url = route.url.as_deref().ok_or_else(|| {
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(ErrorResponse {
                    error: "external_route_missing_url",
                    request_id: Some(request.request_id.clone()),
                    tenant_id,
                }),
            )
        })?;

        let result = state
            .docker
            .infer(url, &request.features)
            .await
            .map_err(|_| {
                (
                    StatusCode::BAD_GATEWAY,
                    Json(ErrorResponse {
                        error: "external_inference_failed",
                        request_id: Some(request.request_id.clone()),
                        tenant_id,
                    }),
                )
            })?;

        return Ok(Json(InferenceResponse {
            request_id: request.request_id,
            tenant_id: request.tenant_id,
            model: route.model.clone(),
            backend: if route.backend == Backend::Docker {
                "docker"
            } else {
                "native"
            },
            worker_id: None,
            prediction: result.prediction,
            inference_time_ns: result.inference_time_ns,
            execution_time_ns: result.execution_time_ns,
            request_total_ns: request_start.elapsed().as_nanos(),
            adapter_roundtrip_ns: Some(result.adapter_roundtrip_ns),
        }));
    }

    if route.backend != Backend::Wasmtime {
        return Err((
            StatusCode::NOT_IMPLEMENTED,
            Json(ErrorResponse {
                error: "backend_adapter_not_implemented",
                request_id: Some(request.request_id),
                tenant_id,
            }),
        ));
    }

    let adapter = state.wasm_models.get(&route.model).ok_or_else(|| {
        (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(ErrorResponse {
                error: "wasmtime_adapter_unavailable",
                request_id: Some(request.request_id.clone()),
                tenant_id,
            }),
        )
    })?;

    let assigned_worker = state.worker_bindings
        .read()
        .expect("worker binding lock poisoned")
        .get(&tenant_key)
        .copied();

    let result = match assigned_worker {
        Some(index) => {
            adapter.infer_on_worker(
                index, request.features
            ).await
        }
        None => {
            adapter.infer(
                request.tenant_id, request.features
            ).await
        }
    }
        .map_err(|_| {
            (
                StatusCode::UNPROCESSABLE_ENTITY,
                Json(ErrorResponse {
                    error: "wasmtime_inference_failed",
                    request_id: Some(request.request_id.clone()),
                    tenant_id,
                }),
            )
        })?;

    Ok(Json(InferenceResponse {
        request_id: request.request_id,
        tenant_id: request.tenant_id,
        model: route.model.clone(),
        backend: "wasmtime",
        worker_id: Some(result.worker_id),
        prediction: result.prediction,
        inference_time_ns: result.inference_time_ns,
        execution_time_ns: result.execution_time_ns,
        request_total_ns: request_start.elapsed().as_nanos(),
        adapter_roundtrip_ns: None,
    }))
}

fn main() -> anyhow::Result<()> {
    let workers: usize = std::env::var("COMET_INGRESS_WORKERS")
        .unwrap_or_else(|_| "2".to_string())
        .parse()?;
    anyhow::ensure!(
        workers > 0 && workers <= 32,
        "COMET_INGRESS_WORKERS must be 1..32"
    );
    println!("Ingress Tokio workers: {workers}");
    tokio::runtime::Builder::new_multi_thread()
        .worker_threads(workers)
        .max_blocking_threads(1)
        .enable_all()
        .build()?
        .block_on(serve())
}

async fn serve() -> anyhow::Result<()> {
    let routes_path = std::env::args()
        .nth(1)
        .unwrap_or_else(|| "research_enhancement/routes.example.json".to_string());

    let routes = load_routes(&routes_path)?;

    println!(
        "Loaded {} admitted tenant routes from {}",
        routes.len(),
        routes_path
    );

    let mut wasm_models = std::collections::HashMap::new();
    let workers: usize = std::env::var("COMET_WASM_WORKERS")
        .unwrap_or_else(|_| "2".to_string()).parse()?;
    for route in routes.values() {
        if route.backend != Backend::Wasmtime || wasm_models.contains_key(&route.model) {
            continue;
        }
        let env_key = format!("COMET_{}_WASM_PATH", route.model.to_ascii_uppercase());
        let path = std::env::var(&env_key).map_err(|_| {
            anyhow::anyhow!("{} is required for Wasmtime model {}", env_key, route.model)
        })?;
        let adapter = WasmAdapter::new(&path, workers)?;
        wasm_models.insert(route.model.clone(), adapter);
    }
    let state = AppState {
        routes: Arc::new(RwLock::new(routes)),
            worker_bindings: Arc::new(
                RwLock::new(
                    std::collections::HashMap::new()
                )
            ),

        wasm_models: Arc::new(wasm_models),
        docker: DockerAdapter::new(),
    };

    let app = Router::new()
        .route("/health", get(health))
        .route("/noop", get(noop))
        .route("/infer", post(infer))
        .route("/admitted-route", post(register_admitted_route))
        .with_state(state);

    let addr = SocketAddr::from(([127, 0, 0, 1], 8200));
    let listener = tokio::net::TcpListener::bind(addr).await?;

    println!("COMET-Wasm V2 common ingress listening on {addr}");

    axum::serve(listener, app).await?;

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use routes::Backend;
    use std::collections::HashMap;

    fn test_state() -> AppState {
        let mut routes = HashMap::new();

        routes.insert(
            "0".to_string(),
            TenantRoute {
                backend: Backend::Wasmtime,
                model: "lr".to_string(),
                url: None,
            },
        );

        AppState {
            routes: Arc::new(RwLock::new(routes)),
            worker_bindings: Arc::new(
                RwLock::new(
                    std::collections::HashMap::new()
                )
            ),

            wasm_models: Arc::new(std::collections::HashMap::new()),
            docker: DockerAdapter::new(),
        }
    }


    fn docker_admission(tenant_id: u64) -> AdmissionRoute {
        AdmissionRoute {
            tenant_id,
            route: TenantRoute {
                backend: Backend::Docker,
                model: "rf_trees_100".to_string(),
                url: Some(
                    "http://127.0.0.1:8085/infer".to_string()
                ),
            },
        }
    }

    #[tokio::test]
    async fn admission_caches_selected_route() {
        let state = test_state();

        let result = register_admitted_route(
            State(state.clone()),
            Json(docker_admission(10)),
        ).await.unwrap();

        assert!(result.0.cached);
        assert_eq!(result.0.backend, "docker");

        let routes = state.routes.read().unwrap();
        assert_eq!(routes["10"].backend, Backend::Docker);
        assert_eq!(routes["10"].model, "rf_trees_100");
    }

    #[tokio::test]
    async fn admission_prevents_existing_route_migration() {
        let state = test_state();

        let result = register_admitted_route(
            State(state.clone()),
            Json(docker_admission(0)),
        ).await;

        assert!(matches!(
            result,
            Err(StatusCode::CONFLICT)
        ));

        let routes = state.routes.read().unwrap();
        assert_eq!(routes["0"].backend, Backend::Wasmtime);
    }

    #[tokio::test]
    async fn admission_rejects_native_backend() {
        let state = test_state();
        let mut admission = docker_admission(11);

        admission.route.backend = Backend::Native;

        let result = register_admitted_route(
            State(state.clone()),
            Json(admission),
        ).await;

        assert!(matches!(
            result,
            Err(StatusCode::BAD_REQUEST)
        ));

        assert!(!state.routes.read().unwrap().contains_key("11"));
    }

    fn request(tenant_id: u64) -> InferenceRequest {
        InferenceRequest {
            request_id: "test-001".to_string(),
            tenant_id,
            model: "lr".to_string(),
            features: vec![1.0, 2.0, 3.0, 4.0],
        }
    }


    #[tokio::test]
    async fn dynamic_admission_preserves_existing_workers() {

        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../wasm/tenant_lr_real/target/",
            "wasm32-unknown-unknown/release/tenant_lr_real.wasm"
        );

        let mut state = test_state();

        let mut models =
            std::collections::HashMap::new();

        models.insert(
            "lr".to_string(),
            WasmAdapter::new(path, 1).unwrap()
        );

        state.wasm_models = Arc::new(models);

        let make_request = |tenant_id| InferenceRequest {
            request_id: format!("admission-{tenant_id}"),
            tenant_id,
            model: "lr".to_string(),
            features: vec![5.1, 3.5, 1.4, 0.2],
        };

        let before = infer(
            State(state.clone()),
            Json(make_request(0))
        ).await.unwrap().0;

        for tenant_id in [10_u64, 20_u64] {

            let result = register_admitted_route(
                State(state.clone()),
                Json(AdmissionRoute {
                    tenant_id,
                    route: TenantRoute {
                        backend: Backend::Wasmtime,
                        model: "lr".to_string(),
                        url: None,
                    },
                })
            ).await.unwrap().0;

            assert!(result.cached);
        }

        let original = infer(
            State(state.clone()),
            Json(make_request(0))
        ).await.unwrap().0;

        let first = infer(
            State(state.clone()),
            Json(make_request(10))
        ).await.unwrap().0;

        let second = infer(
            State(state.clone()),
            Json(make_request(20))
        ).await.unwrap().0;

        assert_eq!(before.worker_id, Some(0));
        assert_eq!(original.worker_id, Some(0));
        assert_eq!(first.worker_id, Some(1));
        assert_eq!(second.worker_id, Some(2));

        assert_eq!(original.prediction, 0);
        assert_eq!(first.prediction, 0);
        assert_eq!(second.prediction, 0);

        let duplicate = register_admitted_route(
            State(state.clone()),
            Json(AdmissionRoute {
                tenant_id: 10,
                route: TenantRoute {
                    backend: Backend::Wasmtime,
                    model: "lr".to_string(),
                    url: None,
                },
            })
        ).await;

        assert!(matches!(
            duplicate,
            Err(StatusCode::CONFLICT)
        ));

        assert_eq!(
            state.wasm_models["lr"].worker_count(),
            3
        );
    }

    #[tokio::test]
    async fn noop_returns_204() {
        assert_eq!(noop().await, StatusCode::NO_CONTENT);
    }

    #[tokio::test]
    async fn health_returns_ok() {
        assert_eq!(health().await, "ok");
    }

    #[tokio::test]
    async fn admitted_tenant_reaches_adapter_boundary() {
        let result = infer(State(test_state()), Json(request(0))).await;
        let (status, body) = result.err().unwrap();

        assert_eq!(status, StatusCode::SERVICE_UNAVAILABLE);
        assert_eq!(body.0.error, "wasmtime_adapter_unavailable");
    }

    #[tokio::test]
    async fn unknown_tenant_is_rejected() {
        let result = infer(State(test_state()), Json(request(99))).await;
        let (status, body) = result.err().unwrap();

        assert_eq!(status, StatusCode::NOT_FOUND);
        assert_eq!(body.0.error, "tenant_not_admitted");
    }

    #[tokio::test]
    async fn empty_features_are_rejected() {
        let mut req = request(0);
        req.features.clear();

        let result = infer(State(test_state()), Json(req)).await;
        let (status, body) = result.err().unwrap();

        assert_eq!(status, StatusCode::BAD_REQUEST);
        assert_eq!(body.0.error, "invalid_inference_request");
    }
}
