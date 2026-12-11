# Enedis Entreprise pour Home Assistant

Intégration Home Assistant pour les **clients professionnels Enedis**. Elle lit la consommation d'un compteur via l'API `mesure_synchrone v3` du portail développeur du compte Enedis entreprise, puis l'importe dans les statistiques de Home Assistant pour le tableau de bord Énergie.

## Ce que fait l'intégration

- Importe l'historique de consommation (jusqu'à 3 ans) dans la statistique `enedis_entreprise:consommation_<PRM>`, à utiliser comme « Consommation du réseau » dans le tableau de bord Énergie.
- Utilise la courbe de charge (pas de 30 min, regroupée par heure) quand elle est disponible pour un jour complet, recalée sur le total journalier Enedis. Sinon, le total du jour est placé sur la première heure de la journée.
- Crée des capteurs : consommation du dernier jour, puissance max du dernier jour, date des dernières données, historique importé jusqu'au.
- Interroge Enedis toutes les 3 heures. Les données sont publiées à J-1.

## Prérequis côté Enedis

1. Compte Enedis entreprise > Vos données énergétiques > Vos API.
2. Dans « État de vos services de données », activer la collecte de la **courbe de charge** (sinon seul le total journalier est disponible).
3. Dans « Mes applications », créer une application et l'abonner à l'API **mesure_synchrone** (v3).
4. Récupérer le client ID et le client secret de l'application, et le numéro de PRM du compteur (Vos compteurs).

## Installation

Dans le Marketplace (HACS), ajouter ce dépôt comme dépôt personnalisé de type « Intégration », installer « Enedis Entreprise », redémarrer, puis Paramètres > Appareils et services > Ajouter une intégration > Enedis Entreprise.

## Dépannage

- **« Enedis ne trouve pas ce compteur pour cette application (… point inexistant) »** : l'application et ses identifiants sont acceptés, mais Enedis ne rattache pas ce PRM au compte. Vérifiez le numéro dans « Vos compteurs ». S'il est bon, ouvrez « Visualiser vos mesures » : si le portail n'affiche aucune donnée pour ce compteur, c'est à Enedis de rendre ses mesures accessibles au compte (Aide & Contact du portail). Attendre ou recréer l'application n'y change rien.
- **« Enedis a refusé la demande : … »** : le texte après les deux-points est la réponse brute d'Enedis ; elle figure aussi dans le journal de Home Assistant.

## Limites

- Pas de temps réel : l'API publie à J-1. Pour du temps réel, utiliser un module TIC sur le compteur.
- Limite Enedis : 5 appels/s et 1000 appels/heure ; l'intégration en fait une poignée toutes les 3 heures (une centaine au tout premier import si la courbe de charge a un historique).
