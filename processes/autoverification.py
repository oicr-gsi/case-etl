import logging
import processes.app_metrics as app_metrics
import utils.metrics_db as metrics_db
import utils.miso as miso
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from model.pinery import MetricLevel, PreprocessedPinerySample, PreprocessedRun
from processes.turnaround_time import parse_date
from utils.metrics_db import RunWithSamples

_QC_STATE_PENDING = "Not Ready"
_QC_STATE_FAILED = "Failed"
_QC_STATE_PASSED = "Ready"

_QC_REASON_PASSED = "Passed"
_QC_REASON_TOPUP = "Top-up Required"
_QC_REASON_FAILED = "Failed"

_AUTOVERIFICATION_USERNAME = "Autoverification"

class AutoverificationMode(StrEnum):
    DISABLED = "disabled"
    DRY_RUN = "dry-run"
    ENABLED = "enabled"


@dataclass
class Decisions:
    passed_runs: list[RunWithSamples] = field(default_factory=list)
    failed_runs: list[RunWithSamples] = field(default_factory=list)
    passed_samples: list[PreprocessedPinerySample] = field(default_factory=list)
    topup_samples: list[PreprocessedPinerySample] = field(default_factory=list)
    failed_samples: list[PreprocessedPinerySample] = field(default_factory=list)


def autoverify_runs(mode: AutoverificationMode, start_date: date,
        runs_by_id: dict[int, PreprocessedRun], sample_ids_by_run: dict[int, set[str]],
        samples_by_id: dict[str, PreprocessedPinerySample], data_output_directory: str,
        miso_url: str = None, miso_key: str = None):
    if mode == AutoverificationMode.DISABLED:
        return
    print("Beginning autoverification")
    decisions = _make_decisions(start_date, runs_by_id, sample_ids_by_run, samples_by_id)
    _process_signoffs(mode, decisions, runs_by_id, data_output_directory, miso_url, miso_key)


def _make_decisions(start_date: date, runs_by_id: dict[int, PreprocessedRun],
        sample_ids_by_run: dict[int, set[str]], samples_by_id: dict[str, PreprocessedPinerySample]
        ) -> Decisions:
    decisions = Decisions()
    for run in runs_by_id.values():
        # skip incomplete runs and already failed runs
        if not run.completion_date or run.qc_state == _QC_STATE_FAILED:
            continue
        # skip runs completed before the autoverify start date
        if start_date and parse_date(run.completion_date) < start_date:
            continue
        sample_ids = sample_ids_by_run.get(run.id, [])
        # skip runs with no samples
        if not sample_ids:
            continue

        run_signoff_needed = run.qc_state == _QC_STATE_PENDING
        run_samples_with_metrics = []
        run_metrics_available = False
        run_values_missing = False
        run_metrics_failing = False
        signoff_passed_run_samples = []
        signoff_topup_run_samples = []
        signoff_failed_run_samples = []
        for sample_id in sample_ids:
            sample = samples_by_id[sample_id]
            # skip samples with no metrics
            if not sample.metrics:
                continue
            # need to check qc_reason too in-case of top-up
            sample_signoff_needed = _sample_signoff_needed(sample)
            # skip if neither sample nor run needs signoff
            if not sample_signoff_needed and not run_signoff_needed:
                continue
            # only useful if run is being signed off and sample has metrics
            run_samples_with_metrics.append(sample)
            sample_run_metrics_available = False
            sample_metrics_available = False
            sample_values_missing = False
            sample_needs_topup = False
            sample_metrics_failing = False
            for metric in sample.metrics.values():
                if metric.metric_level in [MetricLevel.RUN, MetricLevel.LANE]:
                    run_metrics_available = True
                    sample_run_metrics_available = True
                    if metric.qc_passed is None or metric.preliminary:
                        run_values_missing = True
                    elif metric.qc_passed == False:
                        run_metrics_failing = True
                else:
                    sample_metrics_available = True
                    if metric.qc_passed is None or metric.preliminary:
                        sample_values_missing = True
                    elif metric.qc_passed == False:
                        if metric.top_up:
                            sample_needs_topup = True
                        else:
                            sample_metrics_failing = True
            if (sample_signoff_needed and sample_metrics_available and sample_run_metrics_available
                    and not sample_values_missing):
                if sample_metrics_failing:
                    signoff_failed_run_samples.append(sample)
                elif sample_needs_topup:
                    signoff_topup_run_samples.append(sample)
                else:
                    signoff_passed_run_samples.append(sample)

        # Don't mark top-up required if there are related run-libraries still pending
        signoff_topup_run_samples = [x for x in signoff_topup_run_samples
                if not _any_related_still_pending(x, sample_ids, samples_by_id,
                        signoff_passed_run_samples, signoff_topup_run_samples,
                        signoff_failed_run_samples)]

        if run_signoff_needed:
            # skip all if run isn't ready for signoff
            if not run_metrics_available or run_values_missing:
                continue
            # sign off run and skip runlibs if run is failing
            if run_metrics_failing:
                decisions.failed_runs.append(RunWithSamples(run, run_samples_with_metrics))
                continue
            # run is passed - apply all signoff decisions
            decisions.passed_runs.append(RunWithSamples(run, run_samples_with_metrics))
            decisions.passed_samples.extend(signoff_passed_run_samples)
            decisions.topup_samples.extend(signoff_topup_run_samples)
            decisions.failed_samples.extend(signoff_failed_run_samples)
        elif run.qc_state == _QC_STATE_PASSED:
            # run is already passed - apply all sample signoff decisions
            decisions.passed_samples.extend(signoff_passed_run_samples)
            decisions.topup_samples.extend(signoff_topup_run_samples)
            decisions.failed_samples.extend(signoff_failed_run_samples)
    return decisions

def _process_signoffs(mode: AutoverificationMode, decisions: Decisions,
        runs_by_id: dict[int, PreprocessedRun], data_output_directory: str, miso_url: str = None,
        miso_key: str = None):
    match mode:
        case AutoverificationMode.DRY_RUN:
            _log_all_signoffs(decisions, runs_by_id)
        case AutoverificationMode.ENABLED:
            _post_all_signoffs(decisions, runs_by_id, data_output_directory, miso_url, miso_key)
        case _:
            # if disabled, we shouldn't have gotten this far
            raise ValueError(f"Unexpected Autoverification mode: {mode}")

def _log_all_signoffs(decisions: Decisions, runs_by_id: dict[int, PreprocessedRun]):
    print("AUTOVERIFICATION DECISIONS")
    signoffs_by_run_id = {}
    _organize_runs(signoffs_by_run_id, decisions.passed_runs, "Pass")
    _organize_runs(signoffs_by_run_id, decisions.failed_runs, "Fail")
    _organize_samples(signoffs_by_run_id, decisions.passed_samples, "Pass", runs_by_id)
    _organize_samples(signoffs_by_run_id, decisions.topup_samples, "Top-Up", runs_by_id)
    _organize_samples(signoffs_by_run_id, decisions.failed_samples, "Fail", runs_by_id)

    for signoffs in signoffs_by_run_id.values():
        print(f"* {signoffs['run'].name}")
        if signoffs['status']:
            print(f"  * Run: {signoffs['status']}")
        for sample_signoff in sorted(signoffs['samples'], key=lambda x: x['sample'].oicr_internal_name):
            sample = sample_signoff['sample']
            print(f"  * Sample {sample.oicr_internal_name} (L{sample.sequencing_lane}): {sample_signoff["status"]}")

def _organize_runs(signoffs_by_run_id: dict[int, dict], runs: list[RunWithSamples], status: str):
    for run_with_samples in runs:
        run = run_with_samples.run
        signoffs_by_run_id[run.id] = {
            "run": run,
            "status": status,
            "samples": []
        }

def _organize_samples(signoffs_by_run_id: dict[int, dict], samples: list[PreprocessedPinerySample],
        status: str, runs_by_id: dict[int, PreprocessedRun]):
    for sample in samples:
        if not sample.sequencing_run_id in signoffs_by_run_id:
            run = runs_by_id[sample.sequencing_run_id]
            signoffs_by_run_id[sample.sequencing_run_id] = {
                "run": run,
                "status": None,
                "samples": []
            }
        signoffs_by_run_id[sample.sequencing_run_id]['samples'].append({
            "sample": sample,
            "status": status
        })

def _are_merge_samples(sample: PreprocessedPinerySample, other: PreprocessedPinerySample) -> bool:
    return (sample.donor_id == other.donor_id
            and sample.tissue_origin == other.tissue_origin
            and sample.tissue_type == other.tissue_type
            and sample.timepoint == other.timepoint
            and sample.library_design == other.library_design
            and sample.group_id == other.group_id)

def _sample_signoff_needed(sample: PreprocessedPinerySample) -> bool:
    return (sample.qc_state == _QC_STATE_PENDING and sample.qc_reason == _QC_STATE_PENDING)

def _any_related_still_pending(sample, sample_ids, samples_by_id, signoff_passed_run_samples,
        signoff_topup_run_samples, signoff_failed_run_samples) -> bool:
    for other_id in sample_ids:
        if other_id == sample.sample_id:
            continue
        other = samples_by_id[other_id]
        if (_are_merge_samples(sample, other)
                and _sample_signoff_needed(other)
                and other not in signoff_passed_run_samples
                and other not in signoff_topup_run_samples
                and other not in signoff_failed_run_samples):
            return True
    return False

"""
1. record metrics to database
2. post signoff to MISO
3. update output sample
"""
def _post_all_signoffs(decisions: Decisions, runs_by_id: dict[int, PreprocessedRun],
        data_output_directory: str, miso_url: str, miso_key: str):
    metrics_db.init(data_output_directory)
    for run_with_samples in decisions.passed_runs:
        _post_run_signoff(miso_url, miso_key, run_with_samples, True)
    for run_with_samples in decisions.failed_runs:
        _post_run_signoff(miso_url, miso_key, run_with_samples, False)

    run_library_signoffs = []
    for sample in decisions.passed_samples:
        run_library_signoffs.append(miso.make_run_library_qc(sample, _QC_REASON_PASSED))
    for sample in decisions.topup_samples:
        run_library_signoffs.append(miso.make_run_library_qc(sample, _QC_REASON_TOPUP))
    for sample in decisions.failed_samples:
        run_library_signoffs.append(miso.make_run_library_qc(sample, _QC_REASON_FAILED))

    if run_library_signoffs:
        try:
            metrics_db.record_sample_signoffs(decisions.passed_samples, _QC_REASON_PASSED,
                    runs_by_id)
            metrics_db.record_sample_signoffs(decisions.topup_samples, _QC_REASON_TOPUP,
                    runs_by_id)
            metrics_db.record_sample_signoffs(decisions.failed_samples, _QC_REASON_FAILED,
                    runs_by_id)
            miso.post_run_library_qc(miso_url, miso_key, run_library_signoffs)
            for sample in decisions.passed_samples:
                _mark_run_library_signoff(sample, _QC_STATE_PASSED, _QC_REASON_PASSED)
            for sample in decisions.topup_samples:
                _mark_run_library_signoff(sample, _QC_STATE_PENDING, _QC_REASON_TOPUP)
            for sample in decisions.failed_samples:
                _mark_run_library_signoff(sample, _QC_STATE_FAILED, _QC_REASON_FAILED)
        except Exception:
            app_metrics.signoff_failures.inc(len(run_library_signoffs))
            logging.warning("Bulk run-library signoff failed", exc_info=True)


def _post_run_signoff(miso_url: str, miso_key: str, run_with_samples: RunWithSamples,
        qc_passed: bool):
    try:
        metrics_db.record_run_signoff(run_with_samples, qc_passed)
        run = run_with_samples.run
        miso.post_run_qc(miso_url, miso_key, run.id, qc_passed)
        run.qc_state = _QC_STATE_PASSED if qc_passed else _QC_STATE_FAILED
        run.qc_date = date.today().isoformat()
        run.qc_user = _AUTOVERIFICATION_USERNAME
    except Exception:
        app_metrics.signoff_failures.inc()
        logging.warning("Run signoff failed: %s", run_with_samples.run.name, exc_info=True)

def _mark_run_library_signoff(sample: PreprocessedPinerySample, qc_state: str, qc_reason: str):
    sample.qc_state = qc_state
    sample.qc_reason = qc_reason
    sample.qc_date = date.today().isoformat()
    sample.qc_user = _AUTOVERIFICATION_USERNAME
