"""Real cookie login for deterministic API acceptance tests."""


def sign_in(client, username="testadmin", role="admin"):
    import app.main as main

    password = "test-password-only-2026"
    user = main.app.state.product.create_user(username, password, role)
    client.headers["X-BPMN-Client"] = "web"
    response = client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    client.test_user = user
    return user
