"""A minimal stand-in for TWS that speaks enough of its socket protocol for the bridge.

`behaviour` decides what happens to orders:
  fill     filled in full straight away
  never    stays Submitted until cancelled
  partial  2 shares fill, the rest stays Submitted until cancelled
  stuck    stays Submitted and ignores the cancellation
"""

import socket
import struct
import threading

SERVER_VERSION = 157


class FakeTWS:
    def __init__(self, behaviour="fill", account="DU12345", price=100.0, holdings=None):
        self.behaviour = behaviour
        self.account = account
        self.price = price
        self.holdings = dict(holdings or {})
        self.orders = []
        self.cancelled = []
        self.errors = []
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._server.close()

    def _accept(self):
        while True:
            try:
                conn, _ = self._server.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        def send(*fields):
            body = "".join(f"{f}\0" for f in fields).encode()
            conn.sendall(struct.pack(">I", len(body)) + body)

        def read(n):
            data = b""
            while len(data) < n:
                chunk = conn.recv(n - len(data))
                if not chunk:
                    raise ConnectionError
                data += chunk
            return data

        try:
            read(4)  # "API\0"
            read(struct.unpack(">I", read(4))[0])  # supported versions
            send(SERVER_VERSION, "20260101 00:00:00")
            while True:
                message = read(struct.unpack(">I", read(4))[0]).decode()
                self._handle(message.split("\0")[:-1], send)
        except (ConnectionError, OSError):
            pass
        except Exception as e:  # surfaced by the tests
            self.errors.append(repr(e))

    def _status(self, send, order_id, status, filled, total):
        average = self.price if filled else 0
        send(3, order_id, status, filled, total - filled, average, 1, 0, average, 1, "", 0)

    def _handle(self, f, send):
        kind = int(f[0])
        if kind == 71:  # startApi
            send(15, 1, self.account)
            send(9, 1, 1)
        elif kind == 61:  # positions
            for symbol, quantity in self.holdings.items():
                send(61, 3, self.account, 1, symbol, "STK", "", 0, "", "", "SMART", "USD",
                     symbol, symbol, quantity, self.price)
            send(62, 1)
        elif kind in (5, 16):  # open orders
            send(53, 1)
        elif kind == 6:  # account updates
            send(54, 1, self.account)
        elif kind == 76:  # account updates (multi)
            send(74, 1, f[2])
        elif kind == 7:  # executions
            send(55, 1, f[2])
        elif kind == 99:  # completed orders
            send(102)
        elif kind == 9:  # contract details
            req_id, symbol = f[2], f[4]
            send(10, 8, req_id, symbol, "STK", "", 0, "", "SMART", "USD", symbol, symbol,
                 symbol, 1, 0.01, 1, "", "", "SMART", 1, 0, symbol, "ARCA", "", "", "", "",
                 "", "", "", "", 0, 0, 1, "", "", "", "", "ETF")
            send(52, 1, req_id)
        elif kind == 1:  # market data: delayed last price
            send(1, 6, f[2], 68, self.price, 100, 0)
        elif kind == 3:  # place order
            order_id, symbol = int(f[1]), f[3]
            action, total = next(
                (f[i], float(f[i + 1])) for i in range(len(f)) if f[i] in ("BUY", "SELL")
            )
            filled = {"fill": total, "partial": 2.0}.get(self.behaviour, 0.0)
            self.orders.append((order_id, symbol, action, total, filled))
            sign = 1 if action == "BUY" else -1
            self.holdings[symbol] = self.holdings.get(symbol, 0) + sign * filled
            self._status(send, order_id, "Filled" if filled == total else "Submitted",
                         filled, total)
        elif kind == 4:  # cancel order
            order_id = int(f[2])
            self.cancelled.append(order_id)
            if self.behaviour != "stuck":
                order = next(o for o in self.orders if o[0] == order_id)
                self._status(send, order_id, "Cancelled", order[4], order[3])
