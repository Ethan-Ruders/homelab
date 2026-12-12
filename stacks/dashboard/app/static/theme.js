// Applique le thème choisi avant l'affichage (évite un flash sombre/clair). auto | light | dark
(function () {
  var t = localStorage.getItem("theme") || "auto";
  var dark = t === "dark" || (t === "auto" && !matchMedia("(prefers-color-scheme: light)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
