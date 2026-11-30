import os
from pathlib import Path

root = Path.cwd()

base = root / (
    "research_enhancement/reports/wp6_final_evaluation"
)

source = (
    root / "COMET_WP5_Request_Path.py"
).read_text()

start = source.index("BASE = Path(")
end = source.index('data = json.loads(', start)

source = (
    source[:start]
    + 'BASE = Path(os.environ["COMET_WP6_PROFILE_PATH"])\n\n'
    + source[end:]
)

profiles = {
    "rf_trees_400": base / "onboarding/rf_trees_400",
    "svm_c_0p03": base / "onboarding/svm_c_0p03",
    "lr": base / "lr_onboarding"
}

for model, path in profiles.items():

    print(
        f"\n========== WP6 REQUEST PATH: {model} ==========",
        flush=True
    )

    os.environ["COMET_WP6_PROFILE_PATH"] = str(path)

    if (
        path / "REQUEST_PATH_DECOMPOSITION.json"
    ).exists() and (
        path / "REQUEST_PATH_DECOMPOSITION.csv"
    ).exists() and (
        path / "REQUEST_PATH_REPETITIONS.csv"
    ).exists():
        print("Already processed", flush=True)
        continue

    namespace = {
        "__name__": "__main__",
        "os": os
    }

    exec(
        compile(source, "WP6_Request_Path", "exec"),
        namespace
    )

print("\nALL THREE WP6 REQUEST PATH PROFILES COMPLETE",
      flush=True)
