from fastapi import FastAPI

app = FastAPI(title="Local LLM Lab")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
