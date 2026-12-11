from fastapi import FastAPI

app = FastAPI(title="bluestaq notes")


@app.get("/health")
def health():
    return {"status": "ok"}
