# Outils Latitude

Outils Latitude pour Parrot OS et Linux Mint

L’application utilise GTK 3. Elle est conçue pour les bureaux de Parrot OS,
notamment MATE, KDE Plasma et XFCE. L’applet de la barre reste réservé à Cinnamon.

Installation
------------
Décompresse le projet ou télécharge le dépôt avec « Code > Download ZIP ».
Dans un terminal ouvert dans le dossier contenant installer.sh, installe
les dépendances nécessaires si elles ne sont pas déjà présentes.

  sudo apt update
  sudo apt install python3-gi gir1.2-gtk-3.0

Puis lance

  bash installer.sh

Outils Latitude apparaît dans le menu des applications. L’installation se fait
dans ton compte utilisateur. Sous Cinnamon, ajoute --avec-applet pour activer
également l’applet de la barre.

Taille de la fenêtre
-------------------
Redimensionne la fenêtre en tirant ses bords ou ses coins. Le menu
« Taille de fenêtre » propose les tailles Compacte, Normale, Grande et
Plein écran. Pour quitter le plein écran, utilise le raccourci de ton bureau
(généralement F11 selon le gestionnaire) ou sélectionne une autre taille.
Les onglets et leur contenu peuvent défiler lorsque la place manque.

Fonctions
---------
Le moniteur affiche CPU, mémoire, températures et ventilateurs selon les
capteurs exposés par Linux. Le contrôle manuel du ventilateur nécessite un
pilote Dell compatible et une autorisation administrateur.

L’onglet Doublons compare le contenu des fichiers dans le dossier choisi.
Une copie de chaque groupe reste dans le dossier. Vérifie la corbeille avant
de la vider. Le nettoyage des paquets demande une confirmation dans le terminal.

Le test USB utilise un fichier temporaire sur le volume monté et le supprime
à la fin du test.

Capture PNG et vidéo WebM intégrées nécessitent une session X11. Sous Wayland,
ces fonctions ne sont pas disponibles. Pour la vidéo, installe au besoin

  sudo apt install gstreamer1.0-tools gstreamer1.0-plugins-good gstreamer1.0-x

Les raccourcis globaux sont configurés automatiquement sous Cinnamon. Sur un
autre bureau, tu peux les créer dans les paramètres de raccourcis du bureau
avec les commandes suivantes, en adaptant le chemin si XDG_DATA_HOME est défini

  /usr/bin/python3 ~/.local/share/outils-latitude/outils.py --capture-ecran
  /usr/bin/python3 ~/.local/share/outils-latitude/outils.py --filmer

Pour la détection des fenêtres dans Performances sous X11, installe au besoin

  sudo apt install gir1.2-wnck-3.0

L’applet Ressources Latitude nécessite Cinnamon. Le débit IA et SSD dépend
des périphériques et processus présents. Le modèle d’IA est distribué séparément.

Validation
----------
La syntaxe Python et celle de l’installateur ont été vérifiées. Le fonctionnement
sur une installation réelle de Parrot OS reste à confirmer.
