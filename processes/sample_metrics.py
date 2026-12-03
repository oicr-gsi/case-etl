from model.pinery import (ASSAY_METRIC_CATEGORY_BY_QCABLE_TYPE, MetricLevel, MetricType,
        PreprocessedAssay, PreprocessedPinerySample, PreprocessedRun, QcableType, SampleMetric,
        ThresholdType)


def add_metrics_from_assay(sample: PreprocessedPinerySample, assay: PreprocessedAssay,
        metric_category: QcableType, run: PreprocessedRun) -> None:
    all_metric_subcategories = assay.metric_categories.get(
            ASSAY_METRIC_CATEGORY_BY_QCABLE_TYPE.get(metric_category))
    if all_metric_subcategories is None:
        return
    matching_metric_subcategories = [ms for ms in all_metric_subcategories if (
            # If there's a library design on the metric subcategory, it must match
            ms.library_design is None or sample.library_design == ms.library_design
        )]
    for ms in matching_metric_subcategories:
        required_metrics_by_name: dict[str, SampleMetric] = {}
        for metric in ms.metrics:
            metric_type = MetricType.of(metric.name)
            metric_level = metric_type.metric_level if metric_type else MetricLevel.SAMPLE
            threshold_type = ThresholdType(metric.threshold_type)  # Will raise if it encounters a threshold type that is not yet configured

            if metric.applies(sample, run):
                # Add metric to sample
                if metric.name in sample.metrics:
                    # Error only if the metric thresholds are different from what's already on the sample.
                    # A reference sample in the same requisition as multiple tumour samples at different timepoints will be included in multiple cases, and shouldn't error.
                    existing_metric = sample.metrics[metric.name]
                    if metric.matches_thresholds(existing_metric.name, existing_metric.threshold_min, existing_metric.threshold_max, existing_metric.threshold_type):
                        continue
                    else:
                        raise Exception(f"""Attempted to add duplicate metric {metric.name} to {sample.sample_id} with different thresholds.
    Check if:
        - the requisition for sample {sample.sample_id} has multiple assays with different thresholds (ask the lab to fix the req to only have one assay)
        - assay {assay.id} has duplicate metrics for the assay test that the sample is involved with
        - there's a problem with the PreprocessedMetric.matches_thresholds functions.""")
                else:
                    # Include values that come from the sample itself immediately. Others are added later
                    sample.metrics[metric.name] = SampleMetric(
                        name=metric.name,
                        metric_level=metric_level,
                        threshold_type=threshold_type,
                        threshold_min=metric.minimum,
                        threshold_max=metric.maximum,
                        top_up=metric.top_up,
                        value=get_sample_metric_value(sample, metric.name),
                        # Samples that aren't run-libraries use their QC status for boolean metrics
                        qc_passed=(get_qc_passed(sample.qc_state)
                                if sample.sequencing_run_id is None
                                        and threshold_type == ThresholdType.BOOLEAN
                                else None),
                        units=metric.units
                    )
            elif not metric.optional:
                if metric.name in required_metrics_by_name:
                    required_metric = required_metrics_by_name[metric.name]
                    # units are included, but change to "?" if there's a conflict
                    if required_metric.units != metric.units:
                        required_metric.units = '?'
                else:
                    required_metrics_by_name[metric.name] = SampleMetric(
                        name=metric.name,
                        metric_level=metric_level,
                        units=metric.units
                    )
        for required_metric in required_metrics_by_name.values():
            if not required_metric.name in sample.metrics:
                required_metric.add_sample_value(
                        get_sample_metric_value(sample, required_metric.name), False)
                sample.metrics[required_metric.name] = required_metric


def get_sample_metric_value(sample: PreprocessedPinerySample, metric_name: str) -> float:
    match metric_name:
        case None:
            return None
        case "Appropriate volume" | "Volume":
            return sample.volume
        case "Yield" | "Yield (Qubit)":
            if sample.volume is None or sample.concentration is None:
                return None
            return float(sample.volume) * float(sample.concentration)
        case "DV200":
            return sample.dv200
        case "Collapsed Coverage":
            return sample.collapsed_coverage
        case "Quantitative PCR (qPCR)":
            return sample.concentration
        case "Tumour Content":
            return sample.tumour_content
    if metric_name.startswith("Concentration"):
        return sample.concentration
    if metric_name.startswith("Avg Size Distribution"):
        return sample.library_size
    return None


def get_qc_passed(qc_state: str) -> bool:
    match qc_state:
        case "Ready":
            return True
        case "Failed":
            return False
        case _:
            return None
