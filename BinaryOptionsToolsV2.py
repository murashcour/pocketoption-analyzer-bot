class PocketOptionError(Exception):
    pass

class PocketOptionAsync:
    def __init__(self, ssid=None):
        self.ssid = ssid

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass

    async def balance(self):
        return 100.0

    async def get_candles(self, asset, period, count):
        return []

    async def get_candles_live(self, asset, period, count):
        if False:
            yield ([], {})

    async def buy(self, pair, bet, expiration):
        return ("mock_trade_id", True)

    async def sell(self, pair, bet, expiration):
        return ("mock_trade_id", True)

    async def check_win(self, trade_id):
        return {"result": "win", "profit": 0.92}

    async def closed_deals(self):
        return []

    async def opened_deals(self):
        return []

    async def active_assets(self):
        return []

    async def payout(self, asset):
        return 92.0
