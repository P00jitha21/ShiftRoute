"""Quick check that the demo services are up."""
import socket
from getpass import getpass

import httpx

from backend.domain.clock import demo_day


def port_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main():
    for name, port in (("API", 8000), ("MCP admin", 8101), ("MCP employee", 8102)):
        print(f"{name:<14}{'OK' if port_open(port) else 'DOWN'}")
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=180) as client:
        print("Web screens  ", client.get("/app/").status_code)
        login = client.post("/auth/login", json={
            "username": "admin", "password": getpass("Admin password: ")})
        print("Admin login  ", login.status_code)
        if login.is_success:
            client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
            chat = client.post("/chat", json={"thread_id": "smoke",
                                "message": f'Is {demo_day() or "today"} safe?'})
            print("Assistant    ", chat.status_code, chat.json())


if __name__ == "__main__":
    main()