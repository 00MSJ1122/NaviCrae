from commerce_hub.contracts.validation import validate_contract


def test_service_quality_trends_and_stage_metrics_fit_context_requirements():
    # Stage11-13 emits the base15 metrics plus three separate cohort trend points.
    validate_contract(
        "ContextRequirements",
        {
            "metricCodes": ["service_metric_" + str(i) for i in range(18)],
            "evidenceIds": [],
            "includePreferences": True,
            "maxInputTokens": 65536,
        },
    )


def test_operations_explanation_schema_prevents_unsupported_change_render_style(tmp_path):
    from commerce_hub.bootstrap.settings import Settings
    from commerce_hub.modules.intelligence.context.assembler import ContextAssembler

    schema = ContextAssembler(Settings(artifact_root=tmp_path))._schema(
        "DomainExplanation", "A09", metric_only=True
    )
    assert schema["$defs"]["MetricClaim"]["properties"]["renderStyle"] == {"const": "VALUE"}
    assert schema["$defs"]["DomainExplanation"]["properties"]["hypotheses"]["maxItems"] == 0
