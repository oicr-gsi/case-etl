import requests as r
from model.pinery import PreprocessedPinerySample

# post to /api/runs/{runId}/qc-status with body {qcPassed}
def post_run_qc(miso_url: str, miso_key: str, run_id: int, qc_passed: bool):
    body = {
        "qcPassed": qc_passed
    }
    response = r.post(f"{miso_url}/api/runs/{run_id}/qc-status", headers=_make_headers(miso_key), json=body,
            timeout=5)
    response.raise_for_status()

def make_run_library_qc(sample: PreprocessedPinerySample, qc_status: str):
    return {
        "runId": sample.sequencing_run_id,
        "laneNumber": sample.sequencing_lane,
        "aliquotId": sample.sample_id.split("LDI")[-1],
        "qcStatus": qc_status,
        "qcNote": None
    }

# post to /api/run-libraries/qc-statuses with body [{runId, laneNumber, aliquotId, qcStatus, qcNote}]
def post_run_library_qc(miso_url: str, miso_key: str, signoffs: list[dict]):
    response = r.post(f"{miso_url}/api/run-libraries/qc-statuses", headers=_make_headers(miso_key),
            json=signoffs, timeout=30)
    response.raise_for_status()

def _make_headers(miso_key: str):
    return {
        "X-API-KEY": miso_key,
        "Accept": "application/json"
    }
