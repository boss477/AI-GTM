"""Generate a real, synthetic invoice PDF in memory, without sending it."""

from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table


def generate_invoice(customer: str, number: str) -> bytes:
    buffer = BytesIO()
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(buffer, pagesize=A4)
    doc.build(
        [
            Paragraph("DEMO INVOICE — NOT PAYABLE", styles["Title"]),
            Spacer(1, 24),
            Paragraph(f"Invoice {escape(number)}", styles["Normal"]),
            Paragraph(f"Customer: {escape(customer)}", styles["Normal"]),
            Paragraph("Seller: Example GTM Studio · billing@example.invalid", styles["Normal"]),
            Spacer(1, 24),
            Table(
                [
                    ["Description", "Quantity", "Unit USD", "Total USD"],
                    ["Workspace discovery (fixture)", "1", "250.00", "250.00"],
                    ["TOTAL", "", "", "250.00"],
                ]
            ),
            Spacer(1, 24),
            Paragraph(
                "Synthetic data. No bank account. No payment or email is sent.", styles["Normal"]
            ),
        ]
    )
    return buffer.getvalue()
