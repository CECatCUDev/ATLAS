from setuptools import setup

setup(
    name="atlas",
    version="0.2.0",
    description="ATLAS: does adding written instructions to a system prompt change model answers?",
    author="Chris Cloete",
    packages=["atlas"],
    python_requires=">=3.11",
    install_requires=open("requirements.txt").read().split(),
    extras_require={"test": ["pytest"]},
    entry_points={"console_scripts": ["atlas=atlas.cli:main"]},
)
