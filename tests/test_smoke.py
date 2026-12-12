import pytest

from dataguard.contract import validate_line


def test_valid_order():
    data, key, issues = validate_line(b'{"event_id":"order-1","amount_minor":5,"currency":"USD"}')
    assert key == "order-1"
    assert data["amount_minor"] == 5
    assert not issues


@pytest.mark.parametrize(
    ("line", "issue", "key"),
    [
        (b"{", "invalid_json", None),
        (b'{"event_id":"a","event_id":"b"}', "invalid_json", None),
        (b'{"event_id":"a","amount_minor":0,"currency":"USD"}', "amount_minor.minimum", "a"),
        (
            b'{"event_id":"a","amount_minor":5.0,"currency":"USD"}',
            "amount_minor.integer_literal",
            "a",
        ),
        (b'{"event_id":"a","amount_minor":5,"currency":"CAD"}', "currency.enum", "a"),
        (b'{"event_id":"bad\\n","amount_minor":5,"currency":"USD"}', "event_id.identifier", None),
    ],
)
def test_rejections_keep_only_valid_identity(line, issue, key):
    _, event_id, issues = validate_line(line)
    assert issue in issues
    assert event_id == key
