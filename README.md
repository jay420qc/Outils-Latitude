# Outils Latitude

Outils Latitude pour Linux Mint avec Cinnamon

1. Décompresse cette archive.
2. Ouvre un terminal dans le dossier Outils-Latitude.
3. Lance la commande suivante pour installer l’application et l’applet.

   bash installer.sh --avec-applet

L’installation se fait dans ton compte utilisateur. Outils Latitude apparaît
dans le menu Cinnamon. L’applet Ressources Latitude apparaît dans la barre.

Si IA Latitude est lancé depuis son SSD, l’applet affiche aussi le débit
de stockage attribué à l’IA. Les flèches ↓ et ↑ indiquent respectivement la
lecture et l’écriture. Le débit peut rester à zéro quand le modèle est en RAM.
Le modèle d’IA et son lanceur SSD sont distribués séparément.

Le débit SSD correspond aux lectures et écritures du disque externe entier.
Les flèches ↓ et ↑ indiquent la lecture et l’écriture en Mio/s. Le débit IA
mesure séparément les entrées-sorties attribuées à l’instance Ollama.

Clique sur les chiffres dans la barre pour ouvrir les réglages de couleur.
Active « Utiliser une couleur personnalisée », puis choisis la couleur du
texte. Désactive cette option pour retrouver la couleur de ton thème.

L’onglet Doublons compare le contenu des fichiers dans le dossier choisi.
Déplie un groupe pour choisir les copies à mettre à la corbeille.
Une copie de chaque groupe reste dans le dossier. Pour récupérer l’espace,
vide la corbeille après avoir vérifié son contenu.

L’onglet Test USB mesure les vitesses d’un volume USB monté en écrivant
et en relisant un fichier temporaire. Le fichier est supprimé à la fin
du test.

L’onglet Capture enregistre des captures PNG et des vidéos WebM sous X11.
Les images et les vidéos sont rangées dans les dossiers personnels Images
et Vidéos, chacun dans un sous-dossier Captures Latitude.

Les raccourcis par défaut sont Super + F10 pour une image et Super + F9
pour démarrer ou arrêter une vidéo. Super est la touche avec le logo
Windows. Si une combinaison est occupée, l’onglet indique celle qui a été
attribuée. Choisis la durée dans l’onglet Capture avant de lancer une vidéo
au clavier.

Si la vidéo nécessite des paquets supplémentaires sous Linux Mint :

   sudo apt install gstreamer1.0-tools gstreamer1.0-plugins-good

L’onglet Performances affiche le CPU et la RAM estimée des applications
reconnues. Utilise le filtre pour repérer les applications en arrière-plan,
puis confirme la fermeture de celle que tu as choisie. La détection des
fenêtres sous X11 utilise gir1.2-wnck-3.0.

Pour installer seulement l’application, lance bash installer.sh.

Testé sur Linux Mint 22.3 avec Cinnamon. Le moniteur dépend des capteurs que
Linux expose. Le contrôle du ventilateur utilise un pilote Dell compatible
et demande une autorisation administrateur. La suppression des paquets
orphelins utilise APT et demande une confirmation dans le terminal.
