# Changelog

All notable changes to `meal-planner-agent` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased]

### Added

- Dialogue naturel de création et modification d'un planning sur une période de 1 à 31 jours.
- Aperçu et diff avant écriture, confirmation explicite, annulation et double confirmation idempotente.
- Contrôle optimiste `expected_version` et recalcul en cas de changement concurrent.
- Adaptateurs MCP vers Recipe et Meal Planner avec propagation limitée de l'identité et du tenant.
- Interpréteur pydantic-ai à sortie structurée et secret fournisseur résolu depuis Vault.
- Routes REST et tools MCP partageant le même contrat conversationnel.
- Traçabilité de la conversation, du tenant, de l'utilisateur, des outils et des propositions dans `AgentRun`.
- Inclusion de la configuration runtime dans l'image et le package distribués.
- Ciblage sûr des éléments de repas, historique conversationnel cumulatif et sérialisation confirmation/annulation.
