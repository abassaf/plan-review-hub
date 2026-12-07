"""CI only, on GitHub's macOS runners: every name lookup there stalls about 35 s, even
for 127.0.0.1, and http.server's bind calls socket.getfqdn(). The workflow puts this
folder on PYTHONPATH there, so test servers start in time."""
import socket

socket.getfqdn = lambda name="": name or "localhost"
