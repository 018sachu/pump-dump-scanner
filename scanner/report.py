"""Excel report (same layout as the original desktop scanner's report)."""
from __future__ import annotations

import datetime
import os

from openpyxl import Workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def write_structured_excel(results: list, out_path: str, global_mcap_start=None, global_circuit_start=None,
                           global_circuit_end=None, chart_top: int = 50):
    wb = Workbook()
    h_fill = PatternFill("solid", start_color="1F4E79")
    h_font = Font(bold=True, color="FFFFFF")
    RISK_FILLS = {"CRITICAL": "F4A6A6", "HIGH": "FBD9A0", "MEDIUM": "FFF3B0", "LOW": "C6E8C6"}
    
    sorted_results = sorted([r for r in results if r.get('risk_score') is not None], key=lambda x: x.get('rank', 0))
    for r in sorted_results:
        r.setdefault("why_text", "\n".join(f"• {x['text']}" for x in r.get("reasons", [])[:4]))
    
    # --- Summary Sheet ---
    ws_summary = wb.active
    ws_summary.title = "Summary"
    
    if sorted_results:
        scan_period = f"Scan Period: {sorted_results[0].get('date_from')} to {sorted_results[0].get('date_to')}"
        ws_summary.cell(1, 1, scan_period).font = Font(bold=True, italic=True)
        
    summary_cols = [
        ("Rank", "rank", 7), ("Symbol", "symbol", 14), ("ISIN", "isin", 14), ("Company", "company", 25),
        ("Risk Score", "risk_score", 11), ("Risk Level", "risk_label", 11),
        ("Why flagged", "why_text", 75), ("Change", "change.status", 14),
        ("Pump & Dump pts", "factors.pump_dump", 10), ("Circuits pts", "factors.circuits", 10),
        ("Volume & Delivery pts", "factors.volume", 10), ("Mcap Swing pts", "factors.mcap", 10),
        ("Size & Surveillance pts", "factors.size", 10), ("Promoter pts", "factors.promoter", 10),
        ("Series", "series", 8), ("Last Close", "last_close", 12),
        ("Current Mcap (Cr)", "current_mcap_cr", 15),
        ("Circuits (12M)", "circuit_analysis.last_12m", 12), ("Circuits (5Y)", "circuit_analysis.total", 12),
        ("Longest Streak", "circuit_analysis.max_streak", 12),
        ("Peak Multiple", "pump_dump.multiple", 12), ("Fall From Peak %", "pump_dump.drop_pct", 14),
        ("Volume Spike Days (12M)", "volume_detail.volume_spike_days_12m", 14),
        ("Mcap High", "mcap_analysis.overall_peak_mcap", 14),
        ("Mcap Low", "mcap_analysis.overall_trough_mcap", 14),
        ("5Y High (adj.)", "price_analysis.overall_high", 12),
        ("5Y Low (adj.)", "price_analysis.overall_low", 12),
        ("Latest Yr Avg Delivery %", "delivery_analysis.latest_year_avg", 20),
        ("Promoter Holding %", "promoter_holding", 16),
    ]    
    header_row = 2
    for c, (label, _, w) in enumerate(summary_cols, 1): 
        ws_summary.cell(header_row, c, label).fill = h_fill
        ws_summary.cell(header_row, c, label).font = h_font
        ws_summary.column_dimensions[get_column_letter(c)].width = w
        
    for r_idx, res in enumerate(sorted_results, header_row + 1):
        fill_color = RISK_FILLS.get(res.get("risk_label"))
        fill = PatternFill("solid", start_color=fill_color) if fill_color else None
        
        for c_idx, (_, key, _) in enumerate(summary_cols, 1):
            val = res
            for k in key.split('.'):
                if isinstance(val, dict): 
                    val = val.get(k)
                else: 
                    val = None
                    break
                    
            if not isinstance(val, (int, float, str, type(None))):
                val = str(val)
                
            cell = ws_summary.cell(r_idx, c_idx, val)
            if fill and key in ("risk_score", "risk_label"): 
                cell.fill = fill
            if key == "why_text":
                cell.alignment = Alignment(wrap_text=True, vertical="top")
                
        ws_summary.row_dimensions[r_idx].height = 60
        
    ws_summary.freeze_panes = "A3"
    
    # --- Mcap Sheet (with Chart) ---
    ws_mcap = wb.create_sheet("Mcap")
    mcap_headers = [
        "Symbol", "Company", "Current Mcap (Cr)", "Current Date", "Peak Mcap (Cr)", "Peak Date", 
        "Trough Mcap (Cr)", "Trough Date", "Mcap Variation %", "Change from Peak %", "Change from Trough %"
    ]
    
    for c, h in enumerate(mcap_headers, 1): 
        ws_mcap.cell(1, c, h).fill = h_fill
        ws_mcap.cell(1, c, h).font = h_font
        
    chart_data_sheet = wb.create_sheet("_ChartData")
    chart_data_sheet.sheet_state = 'hidden'
    
    for r, res in enumerate(sorted_results, 2):
        d = res.get("mcap_analysis", {})
        if d.get("error"):
            # Still show the symbol + reason instead of leaving a blank row that
            # looks like the data went missing.
            ws_mcap.cell(r, 1, res.get('symbol'))
            ws_mcap.cell(r, 2, res.get('company'))
            ws_mcap.cell(r, 3, f"N/A - {d.get('error')}")
            continue
        
        row_data = [
            res.get('symbol'), res.get('company'), d.get('current_mcap_cr'), d.get('current_date'),
            d.get('overall_peak_mcap'), d.get('peak_date'), d.get('overall_trough_mcap'), d.get('trough_date'),
            d.get('mcap_var_pct'), d.get('peak_change_pct'), d.get('trough_change_pct')
        ]
        for c, val in enumerate(row_data, 1): 
            ws_mcap.cell(r, c, val)
            
        yearly_data = sorted(d.get("yearly_mcap", []), key=lambda x: x['year'])
        if len(yearly_data) >= 2 and r - 2 < chart_top:  # charts only for the top scorers
            start_row = chart_data_sheet.max_row + 1
            chart_data_sheet.cell(start_row, 1, res.get('symbol'))
            chart_data_sheet.cell(start_row, 2, "Year")
            chart_data_sheet.cell(start_row, 3, "Peak Mcap")
            
            for i, yd in enumerate(yearly_data):
                chart_data_sheet.cell(start_row + i + 1, 2, yd['year'])
                chart_data_sheet.cell(start_row + i + 1, 3, yd['peak_mcap'])
                
            chart = LineChart()
            chart.title = f"{res.get('symbol')} - Yearly Mcap"
            chart.style = 13
            chart.y_axis.title = "Mcap (Cr)"
            chart.x_axis.title = "Year"
            
            data = Reference(chart_data_sheet, min_col=3, max_col=3, min_row=start_row, max_row=start_row + len(yearly_data))
            cats = Reference(chart_data_sheet, min_col=2, min_row=start_row + 1, max_row=start_row + len(yearly_data))
            chart.add_data(data, titles_from_data=True)
            chart.set_categories(cats)
            
            ws_mcap.add_chart(chart, f"M{r}")
            ws_mcap.row_dimensions[r].height = 150
            
    # --- Mcap Peak-Trough Dates Sheet ---
    ws_mcap_dates = wb.create_sheet("Mcap Peak-Trough Dates")

    all_first_dates = [r.get("mcap_data_range", {}).get("first_date")
                        for r in sorted_results if r.get("mcap_data_range", {}).get("first_date")]
    all_last_dates = [r.get("mcap_data_range", {}).get("last_date")
                       for r in sorted_results if r.get("mcap_data_range", {}).get("last_date")]
    # Prefer the true database-wide MIN(date) over mcap_daily (passed in as
    # global_mcap_start); it reflects the whole table, not just scanned symbols.
    db_start = global_mcap_start or (min(all_first_dates) if all_first_dates else "N/A")
    db_end = max(all_last_dates) if all_last_dates else "N/A"

    ws_mcap_dates.cell(1, 1, f"NSE Mcap data available since: {db_start} (through {db_end})").font = Font(bold=True, italic=True)

    dates_headers = [
        "Symbol", "Company", "Highest Mcap Captured (Cr)", "Date of Highest Mcap",
        "Lowest Mcap Captured (Cr)", "Date of Lowest Mcap",
        "Mcap Data Captured From", "Mcap Data Captured To"
    ]
    dates_header_row = 2
    for c, h in enumerate(dates_headers, 1):
        ws_mcap_dates.cell(dates_header_row, c, h).fill = h_fill
        ws_mcap_dates.cell(dates_header_row, c, h).font = h_font

    for r, res in enumerate(sorted_results, dates_header_row + 1):
        d = res.get("mcap_analysis", {})
        rng = res.get("mcap_data_range", {})
        if d.get("error"):
            ws_mcap_dates.cell(r, 1, res.get('symbol'))
            ws_mcap_dates.cell(r, 2, res.get('company'))
            ws_mcap_dates.cell(r, 3, f"N/A - {d.get('error')}")
            continue

        row_data = [
            res.get('symbol'), res.get('company'),
            d.get('overall_peak_mcap'), d.get('peak_date'),
            d.get('overall_trough_mcap'), d.get('trough_date'),
            rng.get('first_date'), rng.get('last_date')
        ]
        for c, val in enumerate(row_data, 1):
            ws_mcap_dates.cell(r, c, val)

    ws_mcap_dates.freeze_panes = "A3"

    # --- Circuits ---
    ws_circ = wb.create_sheet("Circuits")
    headers = ["Symbol", "Total Circuits", "Upper", "Lower", "Longest Streak", "Streak Type",
               "First Circuit Date", "Last Circuit Date"]
    for c, h in enumerate(headers, 1): 
        ws_circ.cell(1, c, h).fill = h_fill
        ws_circ.cell(1, c, h).font = h_font
    for r, res in enumerate(sorted_results, 2):
        d = res.get("circuit_analysis", {})
        values = [res["symbol"], d.get("total"), d.get("upper"), d.get("lower"), d.get("max_streak"), d.get("max_streak_type"),
                  d.get("first_circuit_date"), d.get("last_circuit_date")]
        for c, v in enumerate(values, 1):
            ws_circ.cell(r, c, v)

    # --- Data Availability (Mcap + Circuits) ---
    ws_avail = wb.create_sheet("Data Availability")

    all_mcap_first = [r.get("mcap_data_range", {}).get("first_date")
                       for r in sorted_results if r.get("mcap_data_range", {}).get("first_date")]
    all_mcap_last = [r.get("mcap_data_range", {}).get("last_date")
                      for r in sorted_results if r.get("mcap_data_range", {}).get("last_date")]
    all_circ_first = [r.get("circuit_data_range", {}).get("first_date")
                       for r in sorted_results if r.get("circuit_data_range", {}).get("first_date")]
    all_circ_last = [r.get("circuit_data_range", {}).get("last_date")
                      for r in sorted_results if r.get("circuit_data_range", {}).get("last_date")]

    # Prefer the true database-wide MIN/MAX (passed in) over just the scanned
    # symbols, since it reflects the whole table, not only what was scanned.
    mcap_db_start = global_mcap_start or (min(all_mcap_first) if all_mcap_first else "N/A")
    mcap_db_end = max(all_mcap_last) if all_mcap_last else "N/A"
    circ_db_start = global_circuit_start or (min(all_circ_first) if all_circ_first else "N/A")
    circ_db_end = global_circuit_end or (max(all_circ_last) if all_circ_last else "N/A")

    ws_avail.cell(1, 1, f"NSE Mcap data available since: {mcap_db_start} (through {mcap_db_end})").font = Font(bold=True, italic=True)
    ws_avail.cell(2, 1, f"Circuit (band-hit) data available since: {circ_db_start} (through {circ_db_end})").font = Font(bold=True, italic=True)

    avail_headers = [
        "Symbol", "Company",
        "Mcap Data Captured From", "Mcap Data Captured To",
        "Circuit Data Captured From", "Circuit Data Captured To"
    ]
    avail_header_row = 4
    for c, h in enumerate(avail_headers, 1):
        ws_avail.cell(avail_header_row, c, h).fill = h_fill
        ws_avail.cell(avail_header_row, c, h).font = h_font

    for r, res in enumerate(sorted_results, avail_header_row + 1):
        mrng = res.get("mcap_data_range", {})
        crng = res.get("circuit_data_range", {})
        row_data = [
            res.get('symbol'), res.get('company'),
            mrng.get('first_date'), mrng.get('last_date'),
            crng.get('first_date'), crng.get('last_date')
        ]
        for c, val in enumerate(row_data, 1):
            ws_avail.cell(r, c, val)

    ws_avail.freeze_panes = f"A{avail_header_row + 1}"
    for c in range(1, len(avail_headers) + 1):
        ws_avail.column_dimensions[get_column_letter(c)].width = 22

    # --- High Low (wide: years as columns) ---
    ws_price = wb.create_sheet("High Low")
    price_years = sorted({y["year"] for res in sorted_results
                           for y in res.get("price_analysis", {}).get("yearly_prices", [])}, reverse=True)
    price_year_col = {y: i + 4 for i, y in enumerate(price_years)}  # col 1=Symbol, 2=Metric, 3=Overall

    price_headers = ["Symbol", "Metric", "Overall"] + [str(y) for y in price_years]
    for c, h in enumerate(price_headers, 1):
        ws_price.cell(1, c, h).fill = h_fill
        ws_price.cell(1, c, h).font = h_font

    r = 2
    for res in sorted_results:
        d = res.get("price_analysis", {})
        if d.get("error"):
            ws_price.cell(r, 1, res['symbol'])
            ws_price.cell(r, 2, d['error'])
            r += 1
            continue

        yearly = d.get("yearly_prices", [])
        rows_spec = [
            ("High", "overall_high", "high"),
            ("High Date", "overall_high_date", "high_date"),
            ("Low", "overall_low", "low"),
            ("Low Date", "overall_low_date", "low_date"),
            ("Var %", "overall_var_pct", "var_pct"),
        ]
        for metric_label, overall_key, year_key in rows_spec:
            ws_price.cell(r, 1, res["symbol"])
            ws_price.cell(r, 2, metric_label)
            ws_price.cell(r, 3, d.get(overall_key))
            for y in yearly:
                c = price_year_col.get(y["year"])
                if c:
                    ws_price.cell(r, c, y[year_key])
            r += 1
            
    # --- Delivery (wide: years as columns) ---
    ws_deliv = wb.create_sheet("Delivery")
    deliv_years = sorted({y["year"] for res in sorted_results
                           for y in res.get("delivery_analysis", {}).get("yearly_avg", [])}, reverse=True)
    deliv_year_col = {y: i + 2 for i, y in enumerate(deliv_years)}  # col 1=Symbol

    deliv_headers = ["Symbol"] + [str(y) for y in deliv_years]
    for c, h in enumerate(deliv_headers, 1):
        ws_deliv.cell(1, c, h).fill = h_fill
        ws_deliv.cell(1, c, h).font = h_font

    r = 2
    for res in sorted_results:
        d = res.get("delivery_analysis", {})
        ws_deliv.cell(r, 1, res["symbol"])
        if d.get("error"):
            ws_deliv.cell(r, 2, d['error'])
        else:
            for y in d.get("yearly_avg", []):
                c = deliv_year_col.get(y["year"])
                if c:
                    ws_deliv.cell(r, c, y["avg_deliv_pct"])
        r += 1

    # --- Skipped (symbols that could not be scored) ---
    # Previously these were silently left out of the report entirely.
    skipped = [r for r in results if r.get('risk_score') is None]
    if skipped:
        ws_skip = wb.create_sheet("Skipped")
        for c, h in enumerate(["Symbol", "Company", "Reason"], 1):
            ws_skip.cell(1, c, h).fill = h_fill
            ws_skip.cell(1, c, h).font = h_font
        for r, res in enumerate(skipped, 2):
            ws_skip.cell(r, 1, res.get('symbol'))
            ws_skip.cell(r, 2, res.get('company'))
            ws_skip.cell(r, 3, res.get('error') or "Unknown")

    # --- Formatting ---
    # Rows above the header hold long one-line titles; don't let them blow up
    # column A's width.
    first_data_row = {"Mcap Peak-Trough Dates": 2, "Data Availability": 4}
    for sheet in wb:
        if sheet.title == "_ChartData": continue
        if sheet.title == "Summary": 
            sheet.column_dimensions['G'].width = 75
        else:
            start = first_data_row.get(sheet.title, 1)
            for col in sheet.iter_cols(min_row=start):
                max_length = 0
                column = col[0].column_letter
                for cell in col:
                    if cell.value is not None:
                        max_length = max(max_length, len(str(cell.value)))
                sheet.column_dimensions[column].width = min(max_length + 2, 60)
                
    return _save_workbook(wb, out_path)

def _save_workbook(wb, out_path: str) -> str:
    """Save the workbook; if the target is locked (typically because it's
    still open in Excel), save next to it with a timestamp instead of losing
    the whole scan. Returns the path actually written."""
    try:
        wb.save(out_path)
        return out_path
    except PermissionError:
        base, ext = os.path.splitext(out_path)
        alt = f"{base}_{datetime.datetime.now():%Y%m%d_%H%M%S}{ext or '.xlsx'}"
        wb.save(alt)
        return alt
