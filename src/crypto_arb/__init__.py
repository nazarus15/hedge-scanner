"""Prediction markets (Polymarket, Kalshi) vs options (Deribit, OKX, Bybit, Binance) arbitrage scanner.

Read-only screening: the package never places orders. Strategy, formulas and venue rules:
docs/PREDICT_OPTIONS_ARB_SPEC.md. The trade plan / executor layer (execution.py) is the seam where an
automated bot could be plugged in later — today only the paper executor exists.
"""

__version__ = "0.1.0"
