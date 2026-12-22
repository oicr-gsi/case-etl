from dataclasses import dataclass, field
from datetime import datetime
from model.pinery import MetricLevel, PreprocessedPinerySample, PreprocessedRun, SampleMetric
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, UniqueConstraint, create_engine, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship


@dataclass
class RunWithSamples:
    run: PreprocessedRun
    samples: list[PreprocessedPinerySample] = field(default_factory=list)


class Base(DeclarativeBase):
    pass


class RunSignoffModel(Base):
    __tablename__ = "run_signoffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[int] = mapped_column(Integer)
    run_name: Mapped[str] = mapped_column(String(255))
    qc_passed: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    metrics: Mapped[list["RunMetricModel"]] = relationship(
            back_populates="run_signoff", cascade="all, delete-orphan")


class RunMetricModel(Base):
    __tablename__ = "run_metrics"
    __table_args__ = (
        UniqueConstraint("run_signoff_id", "name", name="uq_run_signoff_metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_signoff_id: Mapped[int] = mapped_column(ForeignKey("run_signoffs.id"))
    name: Mapped[str] = mapped_column(String(100))
    value: Mapped[float | None] = mapped_column(Float)
    run_signoff: Mapped["RunSignoffModel"] = relationship(back_populates="metrics")
    lane_values: Mapped[list["LaneMetricValueModel"]] = relationship(
            back_populates="run_metric", cascade="all, delete-orphan")

    @classmethod
    def from_sample_metric(cls, source: SampleMetric) -> SampleMetricModel:
        model = cls(
            name=source.name,
            value=source._value
        )
        if source.run_values:
            for lane_number, lane_values in source.run_values.items():
                for read, value in lane_values.items():
                    model.lane_values.append(LaneMetricValueModel(
                        lane_number=lane_number,
                        read=read,
                        value=value
                    ))
        return model


class LaneMetricValueModel(Base):
    __tablename__ = "lane_metrics"
    __table_args__ = (
        UniqueConstraint("run_metric_id", "lane_number", "read", name="uk_run_signoff_lane_read"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_metric_id: Mapped[int] = mapped_column(ForeignKey("run_metrics.id"))
    lane_number: Mapped[int] = mapped_column(Integer)
    read: Mapped[str | None] = mapped_column(String(2))
    value: Mapped[float | None] = mapped_column(Float)
    run_metric: Mapped["RunMetricModel"] = relationship(back_populates="lane_values")


class SampleSignoffModel(Base):
    __tablename__ = "sample_signoffs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sample_id: Mapped[str] = mapped_column(String(32))
    run_name: Mapped[str | None] = mapped_column(String(255))
    sample_name: Mapped[str] = mapped_column(String(100))
    qc_status: Mapped[str] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    metrics: Mapped[list["SampleMetricModel"]] = relationship(
            back_populates="sample_signoff", cascade="all, delete-orphan")


class SampleMetricModel(Base):
    __tablename__ = "sample_metrics"
    __table_args__ = (
        UniqueConstraint("sample_signoff_id", "name", name="uk_sample_signoff_metric"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sample_signoff_id: Mapped[int] = mapped_column(ForeignKey("sample_signoffs.id"))
    name: Mapped[str] = mapped_column(String(100))
    value: Mapped[float | None] = mapped_column(Float)
    sample_signoff: Mapped["SampleSignoffModel"] = relationship(back_populates="metrics")

    @classmethod
    def from_sample_metric(cls, source: SampleMetric) -> SampleMetricModel:
        return cls(
            name=source.name,
            value=source._value
        )


_engine = None


def init(data_output_directory: str):
    global _engine
    _engine = create_engine(f"sqlite:///{data_output_directory}/autoverification.db")
    Base.metadata.create_all(_engine)


def record_run_signoff(run_with_samples: RunWithSamples, qc_passed: bool):
    with Session(_engine) as session:
        signoff = RunSignoffModel(
            run_id=run_with_samples.run.id,
            run_name=run_with_samples.run.name,
            qc_passed=qc_passed
        )
        metrics_by_name: dict[str, SampleMetric] = {}
        for sample in run_with_samples.samples:
            for metric in sample.metrics.values():
                # only include run and lane metrics
                if metric.metric_level not in [MetricLevel.RUN, MetricLevel.LANE]:
                    continue
                previous = metrics_by_name.get(metric.name)
                if previous:
                    # it's fine if thresholds are different, but the values should always match
                    if metric.value != previous.value or metric.run_values != previous.run_values:
                        raise Exception(f"Run {run_with_samples.run.name} has conflicting values for {metric.name}")
                else:
                    metrics_by_name[metric.name] = metric

        signoff.metrics = [RunMetricModel.from_sample_metric(x) for x in metrics_by_name.values()]

        session.add(signoff)
        session.commit()


def record_sample_signoffs(samples: list[PreprocessedPinerySample], qc_status: str,
        runs_by_id: dict[int, PreprocessedRun]):
    with Session(_engine) as session:
        for sample in samples:
            run = runs_by_id[sample.sequencing_run_id]
            signoff = SampleSignoffModel(
                sample_id=sample.sample_id,
                run_name=run.name,
                sample_name=sample.oicr_internal_name,
                qc_status=qc_status,
                metrics=[SampleMetricModel.from_sample_metric(x) for x in sample.metrics.values()
                        if x.metric_level == MetricLevel.SAMPLE]
            )
            session.add(signoff)
        session.commit()
