// Applied before the page renders, so a saved dark/light choice doesn't flash.
try { var t = localStorage.getItem("pd-theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) {}
