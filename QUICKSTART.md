# Quickstart — meal-planner-agent

## Rôle

`meal-planner-agent` expose les suggestions structurées historiques et un dialogue de
planification. Le dialogue lit `recipe` et `meal-planner` via MCP, retourne un aperçu,
puis n'écrit qu'après confirmation explicite.

## Ports locaux

- API agent : `8016`
- MCP HTTP / SSE : `8014`
- Probes : `9016`
- MCP Recipe consommé : `8001`
- MCP Meal Planner consommé : `8011`

## Installation

Depuis la racine du repo :

```bash
uv sync --group dev
make quality
```

Depuis la racine du workspace, le démarrage recommandé reste :

```bash
./rekipe_dev.sh up meal-planner-agent
```

Le lancement manuel est également disponible :

```bash
uv run python main_api.py
uv run python main_mcp_http.py
```

## Configuration du dialogue

La configuration versionnée est dans `config/conversation.json` :

- fournisseur et modèle LLM ;
- URLs des MCP `recipe` et `meal-planner` ;
- délai maximal des appels MCP ;
- mapping du secret LLM vers Vault.

Le secret OpenAI est lu depuis le chemin Vault
`kv/rekipe/meal-planner-agent/openai` (champ `value`). Depuis la racine du
workspace, `scripts/bootstrap_rekipe_dev_vault.sh` provisionne ce chemin à partir
de la variable locale `OPENAI_API_KEY` déjà présente dans `.env.dev`. La clé n'est
ni lue au démarrage du service, ni copiée dans un fichier versionné ; elle est
résolue au premier tour qui nécessite le LLM.

Surcharges disponibles :

| Variable | Rôle |
|---|---|
| `MEAL_PLANNER_AGENT_LLM_PROVIDER` | `openai` ou `anthropic` |
| `MEAL_PLANNER_AGENT_LLM_MODEL` | modèle utilisé par pydantic-ai |
| `MEAL_PLANNER_AGENT_LLM_BASE_URL` | endpoint compatible optionnel |
| `MEAL_PLANNER_AGENT_RECIPE_MCP_URL` | URL du MCP Recipe |
| `MEAL_PLANNER_AGENT_PLANNING_MCP_URL` | URL du MCP Meal Planner |
| `MEAL_PLANNER_AGENT_MCP_TIMEOUT_SECONDS` | délai MCP, de 1 à 300 secondes |

## Contrat REST conversationnel

Les trois routes partagent le même comportement métier que les tools MCP :

- `POST /v1/agent/meal-plans/conversation` : interprète et propose, sans écrire ;
- `POST /v1/agent/meal-plans/conversation/confirm` : applique une proposition exacte ;
- `POST /v1/agent/meal-plans/conversation/cancel` : annule sans écrire.

Exemple local avec le bypass d'authentification de développement :

```bash
curl -fsS http://127.0.0.1:8016/v1/agent/meal-plans/conversation \
  -H 'Content-Type: application/json' \
  -H 'X-Rekipe-Tenant-Id: fc880718-cfc4-57e4-b7c5-2ceaad4199af' \
  -d '{
    "conversation_id": "demo-planning-1",
    "message": "Planifie les dîners du 14 au 16 décembre pour quatre personnes, sans poisson.",
    "date_start": "2026-12-14",
    "date_end": "2026-12-16"
  }'
```

La réponse `confirmation_required` contient le `proposal_id`, le diff et, pour une
modification, l'`expected_version`. Ces valeurs doivent être renvoyées telles quelles :

```bash
curl -fsS http://127.0.0.1:8016/v1/agent/meal-plans/conversation/confirm \
  -H 'Content-Type: application/json' \
  -H 'X-Rekipe-Tenant-Id: fc880718-cfc4-57e4-b7c5-2ceaad4199af' \
  -d '{
    "conversation_id": "demo-planning-1",
    "proposal_id": "<proposal-id>",
    "expected_version": 3
  }'
```

`expected_version` est omis lors de la création d'un nouveau plan. Le plan créé
reste en statut `draft`.

## Tools MCP conversationnels

- `plan_meals_conversationally`
- `confirm_meal_plan_proposal`
- `cancel_meal_plan_proposal`

Le premier tool ne déclenche jamais d'écriture. La confirmation appelle uniquement
`create_meal_plan` ou `patch_meal_plan_slots`, puis relit le plan enregistré. Une
confirmation répétée est idempotente. Si la version a changé, l'agent recalcule un
aperçu et demande une nouvelle confirmation.

## États retournés

- `clarification_required`
- `confirmation_required`
- `applied`
- `conflict`
- `cancelled`
- `no_change`
- `failed`

Les erreurs brutes du fournisseur LLM ne sont pas retournées. Les critères dont la
donnée source ou le contrat métier n'existe pas sont signalés comme non supportés,
sans prétendre qu'ils ont été appliqués.
