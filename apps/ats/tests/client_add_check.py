"""Who may add a client, and what it maps. Run by smoke_test.sh.

Usage: python tests/client_add_check.py <base_url> <admin_password>

Any team member may add a client; a client viewer may not. A recruiter limited to mapped
clients is mapped to a client they create, but never to an existing client (an admin does
that). A recruiter who sees all clients stays unmapped, so they keep seeing all. Synthetic data.
"""
import secrets
import sys

import requests

BASE, PASSWORD = sys.argv[1], sys.argv[2]
TAG = secrets.token_hex(3)


def login(username, password):
    s = requests.Session()
    res = s.post(f"{BASE}/login", data={"username": username, "password": password}, allow_redirects=False, timeout=10)
    assert res.status_code == 302, f"login {username}: {res.status_code}"
    return s


def add_user(admin, role, name):
    username, password = f"smoke-{name}-{TAG}", f"smoke-pw-{TAG}"
    res = admin.post(f"{BASE}/api/users", timeout=10, json={
        "username": username, "password": password, "role": role,
        "name": f"Smoke {name} {TAG}", "email": f"{username}@example.com"})
    assert res.status_code == 200, f"add {role}: {res.status_code} {res.text[:200]}"
    return login(username, password), res.json()["team_member_id"]


def add_client(s, name):
    return s.post(f"{BASE}/api/clients", json={"client_name": name}, timeout=10)


def client_names(s):
    return {c["client_name"] for c in s.get(f"{BASE}/api/clients", timeout=10).json()}


def main():
    admin = login("admin", PASSWORD)
    existing = f"Smoke Existing Client {TAG}"
    existing_id = add_client(admin, existing).json()["client"]["id"]
    mapped = f"Smoke Mapped Client {TAG}"
    mapped_id = add_client(admin, mapped).json()["client"]["id"]

    viewer, _ = add_user(admin, "Client Viewer", "client-viewer")
    assert add_client(viewer, f"Smoke Viewer Client {TAG}").status_code == 403, "a client viewer added a client"

    # A recruiter who sees every client adds one and still sees every client
    free, _ = add_user(admin, "Recruiter", "client-free")
    res = add_client(free, f"Smoke Free Client {TAG}")
    assert res.status_code == 200 and res.json()["created"], f"recruiter could not add a client: {res.status_code}"
    assert existing in client_names(free), "adding a client limited the recruiter to that client"

    # A recruiter limited to mapped clients is mapped to a client they create...
    limited, member = add_user(admin, "Recruiter", "client-limited")
    res = admin.put(f"{BASE}/api/team/{member}/clients", json={"client_ids": [mapped_id]}, timeout=10)
    assert res.status_code == 200, f"map recruiter: {res.status_code}"
    new = f"Smoke New Client {TAG}"
    res = add_client(limited, new)
    assert res.status_code == 200 and res.json()["created"], f"limited recruiter could not add a client: {res.status_code}"
    assert new in client_names(limited), "the new client was not mapped to the recruiter who added it"
    # ...but adding an existing client does not map it
    res = add_client(limited, existing.upper())
    assert res.status_code == 409, f"an existing client was handed out: {res.status_code}"
    assert existing not in client_names(limited), "the recruiter was mapped to an existing client"
    res = add_client(limited, mapped)
    assert res.status_code == 200 and not res.json()["created"], "re-adding a mapped client failed or duplicated it"
    assert sum(1 for c in admin.get(f"{BASE}/api/clients", timeout=10).json()
               if c["client_name"].lower() == existing.lower()) == 1, "the client was added twice"
    assert existing_id
    print("client add check passed (any team member, mapping, no duplicates)")


if __name__ == "__main__":
    main()
