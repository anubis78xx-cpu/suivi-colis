# Suivi Colis

Suivez tous vos colis au même endroit, sans aller sur le site de chaque transporteur. Appli Windows, plus une version Android.

- Collez un ou plusieurs numéros de suivi : l'appli devine le transporteur et affiche tout l'historique.
- Statuts clairs : En route, À retirer, Livré, Problème, Pas encore d'info.
- Bouton **Mes mails** : cherche les numéros de suivi dans vos mails d'expédition Outlook (lecture seule) et vous propose de les suivre.
- La liste se garde et s'actualise à l'ouverture puis toutes les 30 minutes.

## Transporteurs suivis directement

| Source | Transporteurs | Accès |
|---|---|---|
| La Poste | Colissimo, Chronopost, lettres suivies | gratuit |
| Cainiao | AliExpress et la plupart des expéditeurs chinois | gratuit |
| 4PX | expéditeur AliExpress | gratuit |
| GLS | GLS France et Europe | gratuit |
| bpost | poste belge | gratuit |
| FedEx | FedEx, lu dans une fenêtre cachée | gratuit |
| DHL | DHL | clé gratuite (developer.dhl.com) |
| KeyDelivery | UPS, Mondial Relay, DPD, Colis Privé et des centaines d'autres | compte gratuit, 50 colis par mois |

Les clés se mettent dans ⚙ Réglages. Sans réponse, l'appli propose un lien vers la page de suivi de chaque transporteur probable.

## Installer

Téléchargez `SuiviColis.exe` dans la page **Releases**.

## Lancer depuis le code

```
pip install pywebview pywin32 pillow
python app.py
```

Construire l'exe : `python build_exe.py`. L'appli Android est dans `android/` (Gradle, JDK 17).

La synchro entre le PC et le téléphone est facultative : elle demande votre propre serveur de synchro, dont l'adresse se met dans les réglages. Sans adresse, chaque appareil garde sa liste.

## Licence

MIT, voir `LICENSE`.
