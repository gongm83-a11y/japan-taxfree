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
    """행 단위 접근. 시트 전체를 덮어쓰는 동작은 없다."""

    def __init__(self, sa_info: dict, spreadsheet_key: str):
        creds = Credentials.from_service_account_info(sa_info, scopes=SCOPES)
        self.sh = gspread.authorize(creds).open_by_key(spreadsheet_key)
        self.ws = self._ensure("receipts", COLS)
        self.thumbs = self._ensure("thumbs", THUMB_COLS)

    def _ensure(self, title, cols):
        try:
            ws = self.sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.sh.add_worksheet(title=title, rows=1000, cols=len(cols))
        head = ws.row_values(1)
        if not head:
            ws.append_row(cols, value_input_option="RAW")
        elif head != cols:
            if cols[:len(head)] == head:
                # 구버전 헤더: 뒤에 새 열 이름만 추가 (기존 데이터는 그대로)
                if ws.col_count < len(cols):
                    ws.add_cols(len(cols) - ws.col_count)
                cells = [gspread.Cell(1, i + 1, cols[i]) for i in range(len(head), len(cols))]
                ws.update_cells(cells, value_input_option="RAW")
            else:
                raise RuntimeError(f"'{title}' 시트의 헤더가 예상과 다릅니다: {head}")
        return ws

    def list_all(self) -> pd.DataFrame:
        values = self.ws.get_all_values()
        if not values:
            raise RuntimeError("receipts 시트에서 헤더를 읽지 못했습니다.")
        n = len(COLS)
        rows = [(r + [""] * n)[:n] for r in values[1:]]
        return pd.DataFrame(rows, columns=COLS)

    def append(self, rec: dict):
        self.ws.append_row([_cell(rec[c]) for c in COLS], value_input_option="RAW")

    def _row_of(self, rid: str, ws=None) -> int:
        ids = (ws or self.ws).col_values(1)
        try:
            return ids.index(rid) + 1
        except ValueError:
            raise KeyError(f"id를 찾을 수 없습니다: {rid}")

    def update_fields(self, rid: str, fields: dict):
        r = self._row_of(rid)
        cells = [gspread.Cell(r, COLS.index(k) + 1, _cell(v)) for k, v in fields.items()]
        self.ws.update_cells(cells, value_input_option="RAW")

    def put_thumb(self, rid: str, b64: str):
        self.thumbs.append_row([rid, b64], value_input_option="RAW")

    def get_thumb(self, rid: str) -> str:
        try:
            r = self._row_of(rid, self.thumbs)
        except KeyError:
            return ""
        return self.thumbs.cell(r, 2).value or ""
