# nesflash

Outil en ligne de commande pour utiliser sous Linux le **Flashkit for Classic NES Systems** (KY Technology), sans Windows, Wine ni machine virtuelle.

Un seul script Python 3, sans dépendance.

## Matériel

| | |
|---|---|
| Carte | Flashkit for Classic NES Systems, PCBA Version 2.0 |
| Microcontrôleur | STM32L072RBT6 |
| USB | `0483:5751`, port série virtuel (`/dev/ttyACM*`) |
| Firmware testé | `NES_L072_V000` |
| Système testé | Bazzite |

## Installation

### 1. Télécharger le logiciel d'origine

Le flash a besoin d'un bloc de démarrage de 4 Kio contenu dans le logiciel Windows du fabricant. Ce code appartient à KY Technology : il n'est pas distribué ici.

Lien du fabricant : <https://os-file.oss-cn-beijing.aliyuncs.com/nes_flash_20250304%281%29.exe>

```bash
curl -fL -o nes_flash_20250304.exe "https://os-file.oss-cn-beijing.aliyuncs.com/nes_flash_20250304%281%29.exe"
sha256sum nes_flash_20250304.exe
```

Empreinte SHA-256 attendue :

```
db5d8463bc756fad747242539527df7e8dd3d639f370df7beab82a6767800a27
```

### 2. Extraire le bloc de démarrage

```bash
python3 nesflash.py extract-boot nes_flash_20250304.exe
```

Cette commande crée `boot.bin` à côté du script. Elle n'exécute pas le `.exe` et n'est à lancer qu'une fois. Seule la commande `flash` utilise ce fichier.

### 3. Autoriser l'accès au boîtier (si nécessaire)

Branchez le boîtier et lancez `python3 nesflash.py detect`. S'il est reconnu, passez cette étape.

Si vous obtenez « accès refusé », votre utilisateur n'a pas le droit d'ouvrir le port série. C'est le cas par défaut sur Bazzite, où le port est réservé à `root` et au groupe `dialout`. Ajoutez cette règle udev :

```bash
echo 'SUBSYSTEM=="tty", ATTRS{idVendor}=="0483", ATTRS{idProduct}=="5751", TAG+="uaccess"' | sudo tee /etc/udev/rules.d/70-nes-flashkit.rules
sudo udevadm control --reload
```

Débranchez puis rebranchez le boîtier.

## Utilisation

| Commande | Effet |
|---|---|
| `python3 nesflash.py extract-boot nes_flash_20250304.exe` | Crée `boot.bin`, nécessaire à `flash` (une seule fois, boîtier non requis) |
| `python3 nesflash.py detect` | Teste la communication avec le boîtier |
| `python3 nesflash.py info` | Affiche le titre, le mapper et les tailles |
| `python3 nesflash.py dump sortie.nes` | Copie la cartouche dans un fichier |
| `python3 nesflash.py flash jeu.nes` | **Efface toute la cartouche**, écrit la ROM et la vérifie |
| `python3 nesflash.py read-save partie.sav` | Copie la sauvegarde de la cartouche (8 Kio) |
| `python3 nesflash.py write-save partie.sav` | Remplace la sauvegarde de la cartouche et la vérifie |

Faites un `dump` et un `read-save` avant tout flash. Si un flash est interrompu, relancez-le.

## Limites

- Mappers acceptés : 0 (NROM), 1 (MMC1), 2 (UxROM), 3 (CNROM), 4 (MMC3) et 7 (AxROM).
- Taille maximale : 768 Kio (PRG + CHR).
- `info` et `dump` ne reconnaissent que les cartouches écrites avec ce flasheur, pas les cartouches commerciales d'origine.

## Protocole

Chaque trame envoyée fait 64 octets, complétés par des zéros :

| Octets | Contenu |
|---|---|
| 0 | `55` |
| 1 | Commande |
| 2-3 | Adresse (petit-boutiste) |
| 4-5 | Longueur (petit-boutiste) |
| 6-63 | Données, 58 octets au maximum |

| Commande | Rôle | Réponse |
|---|---|---|
| `00` | Lecture | Les données demandées |
| `02` | Écriture sur le bus | 4 octets |
| `03` | Adresses de déverrouillage de la flash (octets 12, 16, 20 et 24) | 4 octets |
| `04` | Programmation de la flash | 4 octets |
| `80` | Réinitialisation | 4 octets |
| `81` | Identification | 64 octets, commençant par `AA` puis le nom |

## Avertissement

Projet indépendant, sans lien avec KY Technology ni Nintendo. Le protocole a été reconstitué par rétro-ingénierie à des fins d'interopérabilité avec Linux. Aucune ROM ni aucun code du fabricant n'est fourni. Utilisation à vos risques.

## Licence

MIT, voir [LICENSE](LICENSE). Elle ne couvre pas le logiciel de KY Technology ni le fichier `boot.bin` qui en est extrait.
