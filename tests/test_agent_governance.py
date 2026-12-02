from scripts.check_agent_governance import parse_frontmatter, run_checks, secret_line_number


def test_secret_detector_flags_random_credential_without_echoing_value():
    value = "Ab3dEf5hJk7mNp9rSt2vWx4z"
    assert secret_line_number(f"access_token = {value}") == 1


def test_secret_detector_ignores_obvious_placeholder():
    assert secret_line_number("access_token = xxxxxxxxxxxxxxxxxxxxxxxx") is None


def test_frontmatter_parser_reads_required_fields():
    parsed = parse_frontmatter("---\ntitle: sample\nstatus: draft\n---\nbody\n")
    assert parsed is not None
    fields, body_start = parsed
    assert fields["title"] == "sample"
    assert fields["status"] == "draft"
    assert body_start == 4


def test_repository_agent_governance_is_healthy():
    errors = [finding for finding in run_checks() if finding.level == "ERROR"]
    assert errors == []

