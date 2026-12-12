"""The one place dashboard pages get market data from. Pages call
get_data_provider() instead of a vendor library, so switching data vendors
only means changing the provider constructed here."""
import streamlit as st

from src.share_insights_v1.interfaces.data_provider import IDataProvider
from src.share_insights_v1.implementations.data_providers.yahoo_provider import YahooFinanceProvider


@st.cache_resource
def get_data_provider() -> IDataProvider:
    return YahooFinanceProvider()
