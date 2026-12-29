"""Terminal chat against the running API."""
from getpass import getpass
from uuid import uuid4

import httpx


def main():
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=180) as client:
        login = client.post("/auth/login", json={
            "username": input("Username: "), "password": getpass("Password: ")})
        if login.is_error:
            raise SystemExit(login.json()["detail"])
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        thread = uuid4().hex
        while (text := input("\nYou: ").strip()).lower() not in ("", "exit", "quit"):
            body = {"thread_id": thread, "message": text}
            while body:
                response = client.post("/chat", json=body)
                data, body = response.json(), None
                if response.is_error:
                    print("Error:", data["detail"])
                elif data["pending"]:
                    answer = input(f"Approve {data['pending']}? (y/n) ").strip().lower()
                    body = {"thread_id": thread, "approve": answer == "y"}
                else:
                    print("Assistant:", data["reply"])


if __name__ == "__main__":
    main()