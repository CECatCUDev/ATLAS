from setuptools import setup, find_packages

setup(
    name="atlas",
    version="0.1.0",
    description="ATLAS — AI Testing for Legislative and State Standards",
    author="Chris Cloete",
    packages=find_packages(),
    python_requires=">=3.11",
    install_requires=[
        "anthropic>=0.40.0",
        "openai>=1.50.0",
        "google-genai>=1.0.0",
        "groq>=0.11.0",
        "python-dotenv>=1.0.0",
    ],
    entry_points={
        "console_scripts": [
            "atlas=atlas.cli:main",
        ],
    },
)
