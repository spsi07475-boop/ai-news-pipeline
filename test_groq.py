# -*- coding: utf-8 -*-
"""
Quick test to verify the Groq (Gemma) API key and summarizer are working.
Run with: python test_groq.py
"""

import os
import sys

# Force UTF-8 output on Windows
sys.stdout.reconfigure(encoding="utf-8")

from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("GROQ_API_KEY") or os.getenv("GEMMA_API_KEY")
api_base = os.getenv("GEMMA_API_BASE", "https://api.groq.com/openai/v1")
model = os.getenv("GEMMA_MODEL", "gemma2-9b-it")

print("=" * 50)
print("GROQ API TEST")
print("=" * 50)
print(f"  API Base : {api_base}")
print(f"  Model    : {model}")
print(f"  API Key  : {'configured' if api_key else 'NOT SET'}")
print("=" * 50)

if not api_key:
    print("ERROR: GROQ_API_KEY or GEMMA_API_KEY is not set in your .env file!")
    exit(1)

try:
    from openai import OpenAI

    client = OpenAI(api_key=api_key, base_url=api_base)

    print("\nSending test request to Groq...\n")

    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": (
                    "Write a concise news summary in 30 words for this article:\n\n"
                    "Apple has announced its new iPhone 16 with major AI features powered by "
                    "Apple Intelligence. The phone includes a new A18 chip, better camera, and "
                    "ChatGPT integration built directly into Siri."
                ),
            }
        ],
        temperature=0.5,
        max_tokens=100,
    )

    summary = response.choices[0].message.content.strip()

    print("SUCCESS! Groq API is working.\n")
    print(f"  Model used : {response.model}")
    print(f"  Tokens used: {response.usage.total_tokens}")
    print(f"\nSample Summary:\n  {summary}")
    print("\n" + "=" * 50)
    print("Your pipeline is ready to go!")
    print("=" * 50)

except Exception as e:
    print(f"\nFAILED: {e}")
    print("\nPossible causes:")
    print("  - Invalid API key")
    print("  - No internet connection")
    print("  - Groq service is down")
