import gspread
import pandas as pd
from google.oauth2.service_account import Credentials

from .logic import COLS

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
THUMB_COLS = ["id", "b64"]


def _cell(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    return "" if v is None else str(v)


class SheetStore:
    """행 단위 접근. 열 이름(헤더)으로 위치를 찾으므로 열 순서가 달라도 동작한다.
    시트 전체를 덮어쓰는 동작은 없다."""

    def __init__(self, sa_info: dict, spreadsheet_key: str):
        creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        self.sh = gspread.authorize(creds).open_by_key(spreadsheet_key)
        self.ws, self.head = self._ensure("receipts", COLS)
        self.thumbs, self.thead = self._ensure("thumbs", THUMB_COLS)

    def _ensure(self, title, cols):
        try:
            ws = self.sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.sh.add_worksheet(title=title, rows=1000, cols=max(len(cols), 26))
        head = [h.strip() for h in ws.row_values(1)]
        if not any(head):
            ws.append_row(cols, value_input_option="RAW")
            return ws, list(cols)
        if "id" not in head:
            raise RuntimeError(
                f"'{title}' 시트 1행에 'id' 열이 없습니다. 다른 용도로 쓰인 시트로 보입니다. "
                f"현재 1행: {head[:10]}. 이 탭의 이름을 바꾸거나 비운 뒤 다시 시도하세요.")
        missing = [c for c in cols if c not in head]
        if missing:
            start = len(head)
            need = start + len(missing)
            if ws.col_count < need:
                ws.add_cols(need - ws.col_count)
            cells = [gspread.Cell(1, start + i + 1, name) for i, name in enumerate(missing)]
            ws.update_cells(cells, value_input_option="RAW")
            head = head + missing
        return ws, head

    def list_all(self) -> pd.DataFrame:
        values = self.ws.get_all_values()
        if not values:
            raise RuntimeError("receipts 시트를 읽었지만 비어 있습니다(헤더 없음).")
        head = [h.strip() for h in values[0]]
        idx = {name: head.index(name) for name in COLS if name in head}
        rows = []
        for r in values[1:]:
            rows.append([r[idx[c]] if (c in idx and idx[c] < len(r)) else "" for c in COLS])
        return pd.DataFrame(rows, columns=COLS)

    def append(self, rec: dict):
        row = [""] * len(self.head)
        for c in COLS:
            row[self.head.index(c)] = _cell(rec[c])
        self.ws.append_row(row, value_input_option="RAW")

    def _row_of(self, rid: str, ws, head) -> int:
        ids = ws.col_values(head.index("id") + 1)
        try:
            return ids.index(rid) + 1
        except ValueError:
            raise KeyError(f"id를 찾을 수 없습니다: {rid}")

    def update_fields(self, rid: str, fields: dict):
        r = self._row_of(rid, self.ws, self.head)
        cells = [gspread.Cell(r, self.head.index(k) + 1, _cell(v)) for k, v in fields.items()]
        self.ws.update_cells(cells, value_input_option="RAW")

    def put_thumb(self, rid: str, b64: str):
        row = [""] * len(self.thead)
        row[self.thead.index("id")] = rid
        row[self.thead.index("b64")] = b64
        self.thumbs.append_row(row, value_input_option="RAW")

    def get_thumb(self, rid: str) -> str:
        try:
            r = self._row_of(rid, self.thumbs, self.thead)
        except KeyError:
            return ""
        return self.thumbs.cell(r, self.thead.index("b64") + 1).value or ""
