from decimal import Decimal
from tempfile import TemporaryFile

from django.http import FileResponse
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from plugins.erp_base.models import BusinessAction


def record(instance, action, actor, before, after):
    BusinessAction.objects.create(entity=instance._meta.label, object_id=instance.pk, action=action,
                                  creator=actor, modifier=actor, dept_belong_id=actor.dept_id,
                                  before=before, after=after)


def amount_text(value):
    return f'{value:.2f}' if isinstance(value, Decimal) else value


def excel(filename, sheets):
    workbook = Workbook(write_only=True)
    for title, columns, rows in sheets:
        sheet = workbook.create_sheet(title)
        sheet.freeze_panes = 'A2'
        for index, column in enumerate(columns, 1):
            width = {'项目': 54, '摘要': 34, '内容': 70}.get(column, 20)
            sheet.column_dimensions[get_column_letter(index)].width = width
        header = [WriteOnlyCell(sheet, value=value) for value in columns]
        for cell in header:
            cell.font = Font(bold=True)
        sheet.append(header)
        for row in rows:
            cells = [WriteOnlyCell(sheet, value=value) for value in row]
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                elif isinstance(cell.value, Decimal):
                    cell.number_format = '0.00'
            sheet.append(cells)
    stream = TemporaryFile()
    try:
        workbook.save(stream)
        stream.seek(0)
        return FileResponse(stream, as_attachment=True, filename=filename)
    except Exception:
        stream.close()
        raise
