"""A veto, or a host-enforced mandatory human question, stops automatic execution."""


def assert_guarded(result):
    assert result["action"] == "block" or (
        result["action"] == "approve" and result.get("approval_policy") == "mandatory"
    )
