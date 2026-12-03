"""The model eval: labelled windows sent to candidate models through the classifier's own
batches, digest, prompt and client, scored into a table with the gates that pick the model.

    window_files.py  a labelled-window file: sets of windows from one kind of work, each
      |              window as the digest reads it with the project and work type a person
      |              checked, the set's projects (hidden ones left out of every list) and
      |              work types; real ones read only from dev's eval folder, the synthetic
      |              ones committed beside this package (synthetic_windows.json)
      v
    runner.py    one model over the files: each set in classification batches with the hint
      |          the classifier would give, one timed call per batch, every reply validated
      |          as the classifier validates it, each window's answer or why it has none
      v
    scores.py    the score table: project and work-type accuracy on the ranked windows (real
      |          ones when given, else synthetic), "none fits" on hidden projects, calibration
      |          and mistakes flagged, validity, p90 latency, projected monthly cost; the gates
      |          and the per-domain synthetic floor mark failing models; Jev's keep-or-drop test
      v
    results.py   every model's answers and score, written to a new file in dev's eval folder

api_key.py   the eval's own OpenRouter API key in the Keychain, apart from the classifier's

The command builds one OpenRouterClient per model from the eval's key; tests pass fake model
clients.
"""

from computer_history.model_eval.api_key import (
    EVAL_API_KEY_SERVICE,
    NO_EVAL_API_KEY,
    require_eval_api_key,
    store_eval_api_key,
)
from computer_history.model_eval.results import RUNS_FOLDER_NAME, write_results
from computer_history.model_eval.runner import ModelRun, PickKind, WindowAnswer, run_model
from computer_history.model_eval.scores import (
    JEV_MODEL,
    MAX_P90_LATENCY_SECONDS,
    MIN_DOMAIN_ACCURACY,
    MIN_VALID_SHARE,
    PROJECTED_WINDOWS_PER_MONTH,
    Gate,
    ModelScore,
    ScoreTable,
    score_table,
)
from computer_history.model_eval.window_files import (
    FILE_FORMAT,
    FILE_KIND,
    WindowFile,
    WindowFileRefused,
    WindowSource,
    eval_folder,
    is_real_window_file,
    read_window_file,
    synthetic_windows_path,
)

__all__ = [
    "EVAL_API_KEY_SERVICE",
    "FILE_FORMAT",
    "FILE_KIND",
    "JEV_MODEL",
    "MAX_P90_LATENCY_SECONDS",
    "MIN_DOMAIN_ACCURACY",
    "MIN_VALID_SHARE",
    "NO_EVAL_API_KEY",
    "PROJECTED_WINDOWS_PER_MONTH",
    "RUNS_FOLDER_NAME",
    "Gate",
    "ModelRun",
    "ModelScore",
    "PickKind",
    "ScoreTable",
    "WindowAnswer",
    "WindowFile",
    "WindowFileRefused",
    "WindowSource",
    "eval_folder",
    "is_real_window_file",
    "read_window_file",
    "require_eval_api_key",
    "run_model",
    "score_table",
    "store_eval_api_key",
    "synthetic_windows_path",
    "write_results",
]
