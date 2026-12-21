def main() -> None:
    import uvicorn

    from .config import Settings

    settings = Settings.from_env()
    uvicorn.run(
        "mathquestionbank.api:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
    )
