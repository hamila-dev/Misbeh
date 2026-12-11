# Misbeh
<p align="center">
  <img src="./misbeh-avatar.svg" alt="Misbeh logo" width="100" />
</p>
---

## Overview

Misbeh is an AI-powered assistant designed to structure, manage, and retrieve professional information.

It builds a knowledge base from user conversations, projects, skills, experience, and professional documents. The long-term goal is to use this information through Retrieval-Augmented Generation (RAG) to provide context-aware assistance.

**Core principle:** AI proposes. The user approves. Only approved information is persisted.

## Architecture

### Q1 — Backend MVP

```mermaid
flowchart TD
    U[User] --> API[FastAPI]
    API --> CM[Conversation Manager]
    CM --> EX[Information Extractor]
    EX --> GD[Gap Detector]
    GD --> DG[Draft Generator]
    DG --> AP[Approval Service]
    AP -->|Approved| DB[(PostgreSQL)]
    AP -->|Rejected| LOG[Decision Log]
    DB --> LOG
```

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

The RAG pipeline is a planned extension, not part of the initial Q1 MVP.

## Data Model

```mermaid
erDiagram
    USER ||--o{ CONVERSATION : has
    USER ||--|| PROFILE : owns
    CONVERSATION ||--o{ MESSAGE : contains
    CONVERSATION ||--o{ PROFILE_DRAFT : generates
    PROFILE ||--o{ PROFILE_DRAFT : updated_by
    CONVERSATION ||--o{ DECISION_EVENT : records

    USER {
        uuid id PK
    }
    PROFILE {
        uuid id PK
        uuid user_id FK
        text who_i_am
        text what_im_looking_for
    }
    CONVERSATION {
        uuid id PK
        uuid user_id FK
        string status
    }
    MESSAGE {
        uuid id PK
        uuid conversation_id FK
        string role
        text content
    }
    PROFILE_DRAFT {
        uuid id PK
        uuid conversation_id FK
        jsonb content
        string status
    }
    DECISION_EVENT {
        uuid id PK
        uuid conversation_id FK
        string event_type
        jsonb details
    }
```

## Profile Schema

Example of the structured profile draft exchanged between application components:

```json
{
  "who_i_am": "Computer Science student interested in AI and software development.",
  "what_im_looking_for": "AI engineering and software development opportunities.",
  "intent_tags": [
    "artificial-intelligence",
    "software-development"
  ],
  "status": "pending_approval"
}
```

The application validates generated data before it can be approved and persisted.

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python, FastAPI |
| Validation | Pydantic |
| Database | PostgreSQL |
| Vector database | ChromaDB / Qdrant (planned) |
| Embeddings | Model adapter (planned) |
| AI integration | Model adapter |
| Orchestration | LangGraph (planned) |
| Testing | Pytest |
| API documentation | OpenAPI / Swagger |

## API Design

| Method | Endpoint | Description |
|---|---|---|
| POST | `/conversations` | Create conversation |
| POST | `/conversations/{id}/messages` | Send message |
| GET | `/conversations/{id}` | Get conversation |
| GET | `/conversations/{id}/draft` | Get generated draft |
| PATCH | `/drafts/{id}` | Edit draft |
| POST | `/drafts/{id}/approve` | Approve draft |
| POST | `/drafts/{id}/reject` | Reject draft |
| GET | `/profiles/{id}` | Get approved profile |

## Roadmap

- [ ] **Q1 — Conversational profile creation:** extraction, validation, drafts, approval, persistence.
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

## Development

The initial implementation is backend-focused.

```bash
uv sync
uv run fastapi dev app/main.py
uv run pytest
```

API documentation: `http://127.0.0.1:8000/docs`

*Commands assume the corresponding project structure and dependencies are implemented.*

---

**Mohamed Hamila** · [GitHub](https://github.com/hamila-dev)
