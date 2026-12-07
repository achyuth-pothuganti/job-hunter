"""Technologies only appear in jobs that existed when the technology did.

A resume that says "built LangGraph agents" in a job that ended in 2019 tells a reader the
resume was padded (LangGraph came out in 2024). Each year below is when the technology was
first publicly available, so the check only catches impossible claims, not unusual ones.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from jobhunt.resume import contains_term

TECH_SINCE: dict[str, int] = {
    # AI
    "Claude Code": 2025,
    "MCP": 2024,
    "Model Context Protocol": 2024,
    "LangGraph": 2024,
    "LangSmith": 2023,
    "Cursor": 2023,
    "GPT-4": 2023,
    "Claude": 2023,
    "Agentic AI": 2023,
    "AI agents": 2023,
    "ChatGPT": 2022,
    "LangChain": 2022,
    "LlamaIndex": 2022,
    "GitHub Copilot": 2021,
    "Copilot": 2021,
    "pgvector": 2021,
    "Vertex AI": 2021,
    "Amazon Bedrock": 2023,
    "Bedrock": 2023,
    "Azure OpenAI": 2021,
    "OpenAI API": 2020,
    "GPT-3": 2020,
    "large language models": 2020,
    "RAG": 2020,
    "retrieval-augmented generation": 2020,
    "Hugging Face": 2019,
    "Pinecone": 2019,
    "vector database": 2019,
    "Streamlit": 2019,
    "PyTorch": 2016,
    "TensorFlow": 2015,
    "Keras": 2015,
    # web and APIs
    "FastAPI": 2018,
    "Pydantic": 2017,
    "React Hooks": 2019,
    "Next.js": 2016,
    "Vue.js": 2014,
    "Vue": 2014,
    "React": 2013,
    "Redux": 2015,
    "GraphQL": 2015,
    "gRPC": 2016,
    "TypeScript": 2012,
    "Material-UI": 2014,
    "Tailwind": 2017,
    "Svelte": 2016,
    "Django REST Framework": 2011,
    "asyncio": 2014,
    # cloud and DevOps
    "Docker": 2013,
    "Kubernetes": 2014,
    "Helm": 2016,
    "Terraform": 2014,
    "GitHub Actions": 2019,
    "Azure DevOps": 2018,
    "Argo CD": 2018,
    "AWS Lambda": 2014,
    "Step Functions": 2016,
    "EventBridge": 2019,
    "API Gateway": 2015,
    "Amazon ECS": 2014,
    "ECS": 2014,
    "EKS": 2018,
    "Fargate": 2017,
    "AWS CDK": 2019,
    "Azure Functions": 2016,
    "AKS": 2018,
    "Cloud Run": 2019,
    "Google Kubernetes Engine": 2015,
    "GKE": 2015,
    "Prometheus": 2015,
    "Grafana": 2014,
    # data
    "Snowflake": 2014,
    "Databricks": 2013,
    "Delta Lake": 2019,
    "Airflow": 2015,
    "Apache Spark": 2014,
    "PySpark": 2014,
    "Kafka": 2011,
    "dbt": 2016,
    "Polars": 2020,
}

NOW = ("present", "till date", "current", "now", "today", "ongoing", "to date")


def end_year(dates: str) -> int | None:
    """The last year of a job's dates: 'Jan 2016 - Jun 2018' -> 2018, 'Mar 2025-Till Date' ->
    this year. None if the dates don't say."""
    low = (dates or "").lower()
    if any(word in low for word in NOW):
        return date.today().year
    years = [int(y) for y in re.findall(r"(?<!\d)(19\d\d|20\d\d)(?!\d)", low)]
    return max(years) if years else None


def too_new(text: str, last_year: int | None) -> list[tuple[str, int]]:
    """Technologies in the text that came out after the job ended."""
    if last_year is None:
        return []
    found = [(t, y) for t, y in TECH_SINCE.items() if y > last_year and contains_term(text, t)]
    # "Claude Code" also matches "Claude": keep the most specific name only.
    names = [t for t, _ in found]
    return [(t, y) for t, y in found if not any(t != o and contains_term(o, t) for o in names)]


def check_master(master: dict[str, Any]) -> list[str]:
    """Timeline problems already in your master resume (for you to fix there)."""
    out = []
    for entry in [*master.get("experience", []), *master.get("projects", [])]:
        last = end_year(entry.get("dates", ""))
        for bullet in entry.get("bullets", []):
            for tech, year in too_new(bullet, last):
                where = entry.get("org") or entry.get("title") or "a job"
                out.append(
                    f"{where} ({entry.get('dates')}) mentions {tech}, which came out in {year}: "
                    f'"{bullet[:90]}{"…" if len(bullet) > 90 else ""}"'
                )
    return out
