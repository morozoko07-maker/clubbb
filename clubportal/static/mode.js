// runs before the page is drawn: light mode if this device chose it
(function(){try{["clubbb-theme","clubbb-potato","clubbb-mode"].forEach(function(k){localStorage.removeItem(k);});if(localStorage.getItem("clubbb-look")==="light")document.documentElement.setAttribute("data-mode","light");}catch(e){}})();
