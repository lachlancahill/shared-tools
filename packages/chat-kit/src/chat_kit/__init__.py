"""
chat-kit: a whole chat app as one Flask factory (research/0007).

    from chat_kit.app import create_app
    from chat_kit.config import AppConfig

    app = create_app(AppConfig(name=..., hello=..., preamble=..., ...))

Deployment settings (project, database, buckets, secrets) are environment variables
read by `chat_kit.constants`; set them before importing anything else from here.
"""
