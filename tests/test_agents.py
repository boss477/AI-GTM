from io import BytesIO

import pytest
from pypdf import PdfReader

from gtm.agents import fixture_leads, hunt, score_intent, strategize
from gtm.invoices import generate_invoice


@pytest.mark.parametrize(
    "text,expected",
    [
        ("New OFFICE in Pune", 9),
        ("opening", 9),
        ("expansion and fit-out", 9),
        ("Renovation", 7),
        ("fit-out", 7),
        ("newsletter", 4),
        ("", 4),
    ],
)
def test_intent_scale(text, expected):
    assert score_intent(text) == expected


def test_ranked_fixtures_and_strategy_use_evidence():
    leads = fixture_leads()
    result = hunt(leads)
    assert [lead["score"] for lead in result] == [9, 7, 4]
    assert result[0]["company"] == "Northstar Workspace"
    assert "Northstar Workspace" in strategize(leads)
    assert leads == fixture_leads()  # no mutation


def test_pdf_is_readable_and_has_correct_totals():
    pdf = generate_invoice("Customer <A&B>", "DEMO-0042")
    assert pdf.startswith(b"%PDF-")
    document = PdfReader(BytesIO(pdf))
    assert len(document.pages) == 1
    text = document.pages[0].extract_text()
    for value in ["NOT PAYABLE", "Customer <A&B>", "DEMO-0042", "250.00", "TOTAL"]:
        assert value in text
