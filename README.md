# Misbeh
<p align="center">
  <img src="./misbeh-avatar.png" alt="Misbeh logo" width="100" />
</p>

---

## Overview

Misbeh is an AI-powered assistant designed to structure, manage, and retrieve professional information.

It builds a knowledge base from user conversations, projects, skills, experience, and professional documents. The long-term goal is to use this information through Retrieval-Augmented Generation (RAG) to provide context-aware assistance.

**Available now (Q1):** a conversation in English, French or Arabic becomes a short professional profile, which the user can edit, approve or reject.

**Core principle:** AI proposes. The user approves. Only approved information is persisted.

## Architecture

### Q1 — Backend MVP

```mermaid
flowchart TD
    U[User] --> API[FastAPI<br/>sign-in, limits]
    API --> CM[Conversation Manager]
    CM --> EX[Information Extractor<br/>AI, facts with quotes]
    EX --> CK{Quote really said<br/>by the user?}
    CK -->|No| X[Dropped]
    CK -->|Yes| GD[Gap Detector<br/>plain code]
    GD -->|Something missing| Q[Next question]
    Q --> U
    GD -->|Complete| DG[Draft Generator<br/>AI]
    DG --> AP[Approval Service]
    AP -->|Edited| AP
    AP -->|Approved| DB[(PostgreSQL<br/>profile)]
    AP -->|Rejected| Q
    AP --> LOG[Decision Log]
```

How the core principle is enforced in code:

- **One door to the profile.** Only the approve action writes to it, and it saves exactly the version the user was looking at.
- **No fact without proof.** The model must copy the user's own words for each fact. If the quote is not in the conversation, the fact is dropped.
- **No invented numbers.** A draft with a year or a figure the user never gave is refused.
- **A failure saves nothing.** If the model does not answer, the conversation stays as it was and the user can send again.

### Target Architecture — With RAG

```mermaid
flowchart TD
    U[User Request] --> API[FastAPI]
    API --> CM[Context Manager]
    CM --> RET[RAG Retriever]
    RET --> KB[(Professional Knowledge Base)]
    KB --> GEN[AI Response Generation]
    GEN --> U
    U -->|New approved information| ING[Knowledge Ingestion]
    ING --> KB
```

The RAG pipeline is a planned extension. It is not built yet.

## Data Model

```mermaid
erDiagram
    USER ||--o{ CONVERSATION : has
    USER ||--o| PROFILE : owns
    USER ||--o{ DAILY_USAGE : counts
    CONVERSATION ||--o{ MESSAGE : contains
    CONVERSATION ||--o{ PROFILE_DRAFT : generates
    PROFILE |o--o{ PROFILE_DRAFT : updated_by
    CONVERSATION ||--o{ DECISION_EVENT : records

    USER {
        uuid id PK
        string subject UK
    }
    PROFILE {
        uuid id PK
        uuid user_id FK
        text who_i_am
        text what_im_looking_for
        array intent_tags
    }
    CONVERSATION {
        uuid id PK
        uuid user_id FK
        string status
        string language
    }
    MESSAGE {
        uuid id PK
        uuid conversation_id FK
        int position
        string role
        text content
    }
    PROFILE_DRAFT {
        uuid id PK
        uuid conversation_id FK
        uuid profile_id FK
        jsonb content
        string status
        int version
    }
    DECISION_EVENT {
        uuid id PK
        uuid conversation_id FK
        string event_type
        jsonb details
    }
    DAILY_USAGE {
        uuid user_id PK
        date day PK
        int messages
    }
```

## Profile Schema

A draft, as `GET /conversations/{id}/draft` returns it:

```json
{
  "id": "0b6c5d0e-6f0e-4c0f-9d59-0f6f5d1f2a11",
  "conversation_id": "5a1f0c1c-3c0b-4f0e-8f1d-7f3d1b7c9e22",
  "status": "pending_approval",
  "version": 1,
  "content": {
    "who_i_am": "Computer Science student interested in AI and software development.",
    "what_im_looking_for": "AI engineering and software development opportunities.",
    "intent_tags": ["artificial-intelligence", "software-development"]
  },
  "created_at": "2026-12-15T10:00:00Z"
}
```

The same rules check the model's drafts, the user's edits and the content being approved.

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python 3.13, FastAPI |
| Validation | Pydantic |
| Database | PostgreSQL, SQLAlchemy, Alembic |
| AI integration | Model adapter for any OpenAI-compatible API (Ollama by default) |
| Sign-in | Tokens from any OpenID Connect provider |
| Testing | Pytest on a real PostgreSQL |
| API documentation | OpenAPI / Swagger |
| Vector database | ChromaDB / Qdrant (planned) |
| Embeddings | Model adapter (planned) |
| Orchestration | LangGraph (planned) |

## API Design

| Method | Endpoint | Description |
|---|---|---|
| POST | `/conversations` | Create conversation |
| POST | `/conversations/{id}/messages` | Send message; returns the next question or a draft |
| GET | `/conversations/{id}` | Get conversation and its decisions |
| GET | `/conversations/{id}/draft` | Get generated draft |
| PATCH | `/drafts/{id}` | Edit draft |
| POST | `/drafts/{id}/approve` | Approve draft |
| POST | `/drafts/{id}/reject` | Reject draft, with an optional reason |
| GET | `/profiles/{id}` | Get approved profile |
| GET | `/me` | Where the user left off |
| DELETE | `/me` | Erase the user and all their data |

Every call needs `Authorization: Bearer <token>`. Editing, approving and rejecting also need the draft's `version`, so nobody approves a text they have not seen.

## Roadmap

- [x] **Q1 — Conversational profile creation:** extraction, validation, drafts, approval, persistence.
- [ ] **Q2 — Knowledge base & Live RAG:** document ingestion, embeddings, semantic retrieval, grounded responses.
- [ ] **Q3 — Workflow orchestration:** multi-step workflows with LangGraph.
- [ ] **Q4 — Evaluation:** extraction accuracy, retrieval relevance, groundedness.
- [ ] **Q5 — MCP integration:** expose selected assistant capabilities to compatible AI clients.
- [ ] **Q6 — Production readiness:** observability, reliability, deployment.

## Engineering Principles

- Structured AI outputs and schema validation.
- Explicit approval before profile updates.
- Separation of AI logic and business logic.
- Traceable decisions and state transitions.
- Retrieval grounded in approved information.

## Run it locally

With Docker and [Ollama](https://ollama.com):

```bash
ollama pull llama3.2
docker compose up --build
```

Or without Docker for the app, using [uv](https://docs.astral.sh/uv/):

```bash
docker compose up -d db
uv sync
uv run alembic upgrade head
uv run uvicorn --factory misbeh.main:create_app
```

Open `http://127.0.0.1:8000/docs`, choose **Authorize**, and enter `dev-token-amira` or `dev-token-karim`. These test users work only in development.

To use another model, set `MISBEH_LLM_BASE_URL`, `MISBEH_LLM_API_KEY` and `MISBEH_LLM_MODEL`. All settings are in [`.env.example`](.env.example). Small local models are fine for trying it out, but they follow the rules less well: expect more repeated questions.

## Development

```bash
uv run prek install                        # git hooks, once
uv run ruff format . && uv run ruff check .
uv run ty check
uv run pytest                              # needs the database: docker compose up -d db
uv run pytest evals -m eval --no-cov       # answer quality, with your real model
```

- [Deploy it](docs/DEPLOY.md)
- [Why it is built this way](docs/decisions/0001-main-choices.md)
- [Report a security problem](SECURITY.md)

---

**Mohamed Hamila** · [GitHub](https://github.com/hamila-dev)
