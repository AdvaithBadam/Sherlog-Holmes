from shared.middleware import application

app = application("user-service")


@app.get("/health")
async def health():
    return {"service": "user-service", "live": True}


@app.get("/users")
async def users():
    return [{"id": 1, "name": "Demo User", "email": "demo@example.com"}]
