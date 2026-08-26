/* NERV waveform — oscilloscope canvas (F5.E)
   Canvas fluido con requestAnimationFrame; se salta si el usuario
   prefiere movimiento reducido (queda el fallback SVG/CSS). */
(function () {
  "use strict";

  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var containers = document.querySelectorAll(
    ".waveform-container[data-canvas]",
  );

  if (reduced || !containers.length) return;

  Array.prototype.forEach.call(containers, function (container) {
    var svg = container.querySelector("svg");
    if (!svg) return;

    var canvas = document.createElement("canvas");
    canvas.width = 600;
    canvas.height = 120;
    container.insertBefore(canvas, svg);
    svg.style.display = "none";

    var ctx = canvas.getContext("2d");
    if (!ctx) {
      canvas.parentNode.removeChild(canvas);
      svg.style.display = "";
      return;
    }

    var layers = [
      {
        amp: 22,
        freq: 1.7,
        phase: 0.0,
        noise: 4,
        alpha: 1.0,
        color: "#00FFFF",
      },
      {
        amp: 16,
        freq: 2.3,
        phase: 2.1,
        noise: 3,
        alpha: 0.6,
        color: "#00FF00",
      },
      {
        amp: 10,
        freq: 3.1,
        phase: 4.4,
        noise: 5,
        alpha: 0.45,
        color: "#FFAA00",
      },
    ];
    var start = performance.now();

    function draw(now) {
      var t = (now - start) / 1000;
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      for (var l = 0; l < layers.length; l++) {
        var layer = layers[l];
        ctx.beginPath();
        ctx.globalAlpha = layer.alpha;
        ctx.strokeStyle = layer.color;
        ctx.lineWidth = 1.5;
        ctx.shadowColor = layer.color;
        ctx.shadowBlur = 6;
        for (var x = 0; x <= canvas.width; x += 6) {
          var u = x / 60 + t * layer.freq * 0.35 + layer.phase;
          var y =
            60 +
            Math.sin(u * Math.PI) * layer.amp +
            Math.cos(t * 0.7 + layer.phase) * layer.noise;
          if (x === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      ctx.shadowBlur = 0;
      ctx.globalAlpha = 1;
      requestAnimationFrame(draw);
    }

    requestAnimationFrame(draw);
  });

  /* ---- F5.F wobble de agujas (volocímetro) --------------------
     El ángulo base sale de data-value/vmin/vmax (start 160°, sweep
     220°); la oscilación es suave y consistente (±2.7° máx), nunca
     cruza umbrales del arco. Reduced-motion → aguja estática. */
  var gauges = document.querySelectorAll(".nerv-gauge[data-wobble]");
  var needles = [];
  Array.prototype.forEach.call(gauges, function (g, i) {
    var needleEl = g.querySelector(".needle");
    if (!needleEl) return;
    var v = parseFloat(g.dataset.value);
    var vmin = parseFloat(g.dataset.vmin || "0");
    var vmax = parseFloat(g.dataset.vmax || "100");
    var span = Math.max(1, vmax - vmin);
    var pct = Math.max(0, Math.min(1, (v - vmin) / span));
    needles.push({
      el: needleEl,
      base: 160 + pct * 220,
      seed: i * 1.37,
    });
  });

  if (needles.length && !reduced) {
    var wobbleStart = performance.now();
    (function wobbleDraw(now) {
      var t = (now - wobbleStart) / 1000;
      for (var i = 0; i < needles.length; i++) {
        var n = needles[i];
        var osc =
          Math.sin(t * 0.9 + n.seed) * 1.8 +
          Math.sin(t * 0.37 + n.seed * 2) * 0.9;
        n.el.style.transform = "rotate(" + (n.base + osc).toFixed(2) + "deg)";
      }
      requestAnimationFrame(wobbleDraw);
    })(wobbleStart);
  }
})();
