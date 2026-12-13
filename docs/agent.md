# Dialogue de planification

## Périmètre

L'agent transforme une demande en langage naturel en intention structurée, mais ne
devient propriétaire d'aucune donnée métier :

- `recipe` décide quelles recettes existent et sont éligibles ;
- `meal-planner` possède plans, slots, présences, préférences et versions ;
- `meal-planner-agent` orchestre les lectures, calcule un diff et conserve seulement
  des `AgentRun` de traçabilité.

Toutes les interactions inter-services passent par MCP.

## Flux conversationnel

1. Authentifier l'appelant et établir le contexte tenant.
2. Lire en parallèle les recettes éligibles et le contexte Meal Planner.
3. Interpréter le message avec une sortie `PlanningIntent` validée par Pydantic.
4. Appliquer les contraintes vérifiables et calculer une proposition déterministe.
5. Retourner un aperçu et un diff `before` / `after`, sans mutation.
6. Attendre `confirm_meal_plan_proposal` ou `cancel_meal_plan_proposal`.
7. À la confirmation, vérifier l'identité, la proposition et la version courante.
8. Écrire une seule fois via le MCP Meal Planner, puis relire l'état enregistré.

Une création produit toujours un plan `draft`. Une confirmation de contenu ne change
pas le statut métier du plan.

## Lectures MCP

Recipe :

- `list_recipes(meal_planner_eligible=true)`

Meal Planner :

- `list_meal_plans`
- `get_meal_plan`
- `get_tenant_preferences`
- `list_household_members`
- `get_household_schedule`
- `list_school_vacation_periods`
- `find_recent_recipe_uuids`

Les appels aval reçoivent uniquement `Authorization`, `X-Tenant-URI` et
`X-Request-ID` lorsqu'ils sont présents.

## Mutations MCP

Deux mutations seulement sont autorisées :

- `create_meal_plan` pour un nouveau brouillon ;
- `patch_meal_plan_slots` pour un brouillon existant, avec `expected_version` et les
  opérations atomiques du domaine.

Un retrait ou remplacement reprend l'`item_uuid` exact lorsque le créneau contient
plusieurs recettes. Le remplacement de toutes les recettes exige le marqueur explicite
`replace_all_recipe_items=true` ; une cible ambiguë déclenche une clarification.

Le client ne rejoue jamais automatiquement une mutation. L'idempotence d'une double
confirmation est assurée par le lien `confirmed_proposal_id` dans les `AgentRun`.
Un verrou local ferme également la fenêtre de double clic au sein d'un processus.

## Conflit de version

Une proposition de modification enregistre la version lue. Au moment de confirmer :

- une version absente ou différente de celle affichée retourne `conflict` sans écrire ;
- si le plan a changé depuis l'aperçu, l'agent relit les sources, recalcule une nouvelle
  proposition et ajoute l'avertissement `plan_changed_since_proposal` ;
- la nouvelle proposition reçoit un nouvel identifiant et exige une confirmation.

## Critères

`PlanningCriteria` sépare :

- `strict_constraints` : exigences déclarées par l'utilisateur ;
- `soft_preferences` : objectifs de classement dont les écarts sont signalés ;
- les filtres vérifiables : recettes, ingrédients, groupes, termes exclus ou requis,
  durée, difficulté, favoris ;
- `unsupported_criteria` : demandes que les données ou contrats actuels ne permettent
  pas de vérifier.

Un critère non supporté interrompt la proposition avec une question explicite. Une
préférence souple est appliquée au mieux et apparaît dans les avertissements. Les
exclusions configurées du tenant sont fusionnées aux exclusions du tour, sans être
copiées durablement dans l'agent.

Une contrainte stricte doit toujours être reliée à un filtre vérifiable. Par exemple,
un type de recette demandé utilise `required_terms` et ne peut pas être déduit par le
LLM si le catalogue ne porte aucun terme ou tag correspondant. Dans ce cas, le critère
est signalé comme non supporté au lieu de choisir silencieusement une recette.

Les segments personnalisés proviennent des préférences du tenant. La période accepte
de 1 à 31 jours ; elle n'est pas codée comme une semaine.

## Traçabilité et confidentialité

Chaque tour crée un `AgentRun` avec :

- tenant, utilisateur, transport et conversation ;
- entrée structurée et proposition ;
- outils appelés ;
- identifiants de proposition et de confirmation ;
- versions dans la proposition et le résultat relu ;
- durée et classe d'erreur générique.

Les jetons d'autorisation et secrets ne sont jamais persistés dans l'`AgentRun`. Le
secret LLM est résolu paresseusement depuis Vault. Les erreurs brutes du fournisseur
ne sont jamais exposées à l'utilisateur.

Le contexte transmis au LLM exclut les métadonnées de stockage et les contenus binaires
embarqués, notamment les avatars en data URI. Le snapshot complet d'une recette reste
dans la candidate interne afin d'être transmis à Meal Planner lors d'une mutation
confirmée, mais il n'est pas ajouté au prompt.

Les `AgentRun` suivent la politique de rétention et de soft delete configurée par le
service. Les vingt derniers tours structurés sont fournis à l'interpréteur afin que le
contexte ne dépende pas uniquement de la dernière réponse. L'isolation tenant repose
sur le contexte de stockage multi-tenant Arclith et les recherches de conversation
ajoutent l'identité utilisateur.

## Contrats exposés

REST :

- `POST /v1/agent/meal-plans/conversation`
- `POST /v1/agent/meal-plans/conversation/confirm`
- `POST /v1/agent/meal-plans/conversation/cancel`

MCP :

- `plan_meals_conversationally`
- `confirm_meal_plan_proposal`
- `cancel_meal_plan_proposal`

Les deux transports appellent le même service applicatif et retournent le même
`MealPlanConversationResult`, exploitable plus tard par le chatbot Gwel.
