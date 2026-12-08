from shared.middleware import application

app = application("auth-service")


@app.get("/health")
async def health():
    return {"service": "auth-service", "live": True}


@app.post("/auth")
async def authenticate():
    return {"authenticated": True, "user_id": 1}
