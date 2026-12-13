"""Generate an honest checked-in badge from pytest's coverage.xml."""

import xml.etree.ElementTree as ET
from pathlib import Path

root = ET.parse("coverage.xml").getroot()
value = round(float(root.attrib["line-rate"]) * 100)
Path("docs/images/coverage.svg").write_text(
    '<svg xmlns="http://www.w3.org/2000/svg" width="124" height="20" role="img" '
    f'aria-label="coverage: {value}%"><title>coverage: {value}%</title>'
    '<rect width="78" height="20" fill="#555"/>'
    '<rect x="78" width="46" height="20" fill="#426b27"/>'
    '<g fill="white" text-anchor="middle" font-family="Verdana,sans-serif" font-size="11">'
    f'<text x="39" y="14">coverage</text><text x="101" y="14">{value}%</text></g></svg>\n',
    encoding="utf-8",
)
