FROM python:3.12-slim

WORKDIR /app

RUN pip install httpx openai telethon bs4 google-api-python-client