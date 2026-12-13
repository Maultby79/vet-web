"""Excel downloads. Text that starts with = + - @ would be run as a formula when opened in Excel, so it is
prefixed with an apostrophe-style guard before it is written."""
import re

from django.http import HttpResponse


def safe_cell(value):
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def workbook_response(filename, title, headers, rows, widths=None):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\[\]:*?/\\]", " ", title)[:31]
    ws.append([safe_cell(h) for h in headers])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for row in rows:
        ws.append([safe_cell(v) for v in row])
    for i, h in enumerate(headers):
        width = (widths[i] if widths else max([len(str(h))] + [len(str(r[i])) for r in rows[:200]] + [8]) + 2)
        ws.column_dimensions[ws.cell(row=1, column=i + 1).column_letter].width = min(width, 60)
    response = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename)
    response["Content-Disposition"] = f'attachment; filename="{safe}"'
    wb.save(response)
    return response
