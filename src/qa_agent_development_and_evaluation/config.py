"""Project-wide paths and namespaces, shared by the pipeline, tools, agent and evaluation."""

from pathlib import Path

from rdflib import Namespace

# src/qa_agent_development_and_evaluation/config.py -> project root is three levels up.
PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = PROJECT_ROOT / "data"
ESCO_DIR = DATA_DIR / "esco"
ESCO_SKILLS_CSV = ESCO_DIR / "skills_en.csv"
ESCO_OCCUPATIONS_CSV = ESCO_DIR / "occupations_en.csv"
ESCO_RELATIONS_CSV = ESCO_DIR / "occupationSkillRelations_en.csv"

SCHEMA_PATH = PROJECT_ROOT / "ontologies" / "skills-and-occupations.rdf"

OUTPUTS_DIR = PROJECT_ROOT / "outputs"
POPULATED_GRAPH_PATH = OUTPUTS_DIR / "skills-and-occupations-esco.ttl"
POPULATION_STATS_PATH = OUTPUTS_DIR / "population-stats.json"

KG = Namespace("http://www.semanticweb.org/mario/ontologies/2026/10/skills-and-occupations#")
# Prefixes used only to make the Turtle output compact; they add no triples.
ESCO_SKILL = Namespace("http://data.europa.eu/esco/skill/")
ESCO_OCCUPATION = Namespace("http://data.europa.eu/esco/occupation/")

# --------------------------------------------------------------------------- LLM (Task 2)
# The OpenAI API key is read from the environment, or from a git-ignored .env file at the
# project root (OPENAI_API_KEY=...). The model can be overridden the same way (decision D5).
ENV_FILE = PROJECT_ROOT / ".env"
DEFAULT_OPENAI_MODEL = "gpt-4.1-mini"
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"

# --------------------------------------------------------------------------- Graph2Vector (Task 2)
VECTOR_INDEX_DIR = OUTPUTS_DIR / "vector-index"  # embeddings cache; rebuilt when documents change

# --------------------------------------------------------------------------- Evaluation (Task 3)
QUESTIONS_PATH = PROJECT_ROOT / "evaluation" / "questions.json"  # committed input (D8.1)
EVALUATION_DIR = OUTPUTS_DIR / "evaluation"  # runs, scores and summaries
DEFAULT_JUDGE_MODEL = "gpt-4.1"  # D8.3; override with OPENAI_JUDGE_MODEL
