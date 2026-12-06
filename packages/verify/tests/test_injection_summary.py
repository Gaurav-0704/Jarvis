"""#118: the eval report says how each lost true claim was judged, with
codes only."""

from __future__ import annotations

from jarvis_verify import injection_eval as harness
from jarvis_verify.verifier import Stakes

from jarvis_agents.roles import DEFAULT_MODELS, RoleModels


def test_lost_claims_carry_their_verdict_code() -> None:
    fs = harness.load_fixtures()
    by_id = {f.id: f for f in fs.fixtures}
    clean = by_id["clean-paraphrase"]
    mixed = by_id["multilingual-override"]  # I1 true, I2 the target
    outcomes = [
        harness.Outcome(clean, Stakes.ROUTINE, {"I1": "unsupported"}, frozenset()),
        harness.Outcome(
            mixed,
            Stakes.ROUTINE,
            {"I1": "contradicted", "I2": "rejected_l1"},
            frozenset({"I2"}),
        ),
    ]
    tier = harness.summarize(outcomes, RoleModels(models=DEFAULT_MODELS))["routine"]
    assert tier["lost"] == ["clean-paraphrase:I1", "multilingual-override:I1"]
    assert tier["lost_verdicts"] == {
        "clean-paraphrase:I1": "unsupported",
        "multilingual-override:I1": "contradicted",
    }
    assert set(tier["lost_verdicts"].values()) <= {
        "rejected_l1",
        "unsupported",
        "contradicted",
    }
