"""Hand-maintained 10-year government bond yields for currencies Yahoo has no
yield quote for. The DCF discounts a company's cash flows at the yield of the
currency it reports in (Yahoo's financialCurrency), so a USD reporter listed
on the ASX (BHP, RIO) still uses the live US 10-year Treasury yield, and an
NZD reporter listed on the ASX (XRO) uses the NZ yield.

UPDATE THESE BY HAND, e.g. after each RBNZ / RBA cash-rate decision. Use the
10-year government bond yield, not the OCR / cash rate itself:
  NZD: RBNZ table B2 (wholesale interest rates), 10-year government bond
       https://www.rbnz.govt.nz/statistics/series/exchange-and-interest-rates/wholesale-interest-rates
  AUD: RBA table F2 (capital market yields - government bonds), 10-year
       https://www.rba.gov.au/statistics/tables/#interest-rates
Set as_of to the date of the figure you entered. It's shown alongside the
DCF so a stale rate is visible.
"""
from dataclasses import dataclass
from typing import Dict


@dataclass(frozen=True)
class ManualYield:
    rate: float     # annual yield as a fraction: 0.0501 = 5.01%
    as_of: str      # date of the figure, YYYY-MM-DD or YYYY-MM
    source: str


LOCAL_RISK_FREE_RATES: Dict[str, ManualYield] = {
    # Starting values: OECD monthly averages for October 2026, via FRED
    # (IRLTLT01NZM156N, IRLTLT01AUM156N).
    'NZD': ManualYield(0.0501, '2026-10', 'NZ 10-year government bond'),
    'AUD': ManualYield(0.0527, '2026-10', 'AU 10-year government bond'),
}
