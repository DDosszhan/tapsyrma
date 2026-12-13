(() => {
  "use strict";

  const menu = document.querySelector(".unit-menu-toggle");
  const navigation = document.querySelector(".portal-nav");
  const picker = document.querySelector(".unit-picker");
  const compact = window.matchMedia("(max-width: 840px)");

  function setMenu(open) {
    if (!navigation || !menu) return;
    menu.hidden = !compact.matches;
    menu.setAttribute("aria-expanded", String(open));
    navigation.hidden = compact.matches && !open;
  }

  if (navigation && menu) {
    navigation.id = menu.getAttribute("aria-controls");
    setMenu(false);
    compact.addEventListener("change", () => setMenu(false));
    menu.addEventListener("click", () => setMenu(navigation.hidden));
  }

  document.addEventListener("click", event => {
    if (picker?.open && !picker.contains(event.target)) picker.open = false;
    if (!event.target.closest(".portal-header")) setMenu(false);
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    if (picker?.open) {
      picker.open = false;
      picker.querySelector("summary").focus();
    }
    if (compact.matches && navigation && !navigation.hidden) {
      setMenu(false);
      menu.focus();
    }
  });

  picker?.addEventListener("toggle", () => {
    const current = picker.querySelector('[aria-current="page"]');
    const list = picker.querySelector(".unit-list");
    if (picker.open && current && list) {
      list.scrollTop = current.offsetTop - (list.clientHeight - current.offsetHeight) / 2;
    }
  });

  const contents = document.querySelector(".unit-toc details");
  if (contents) {
    const narrow = window.matchMedia("(max-width: 1020px)");
    const sections = Array.from(contents.querySelectorAll(".toc-links a"), link => ({
      link, target: document.getElementById(link.hash.slice(1))
    })).filter(section => section.target);
    let active;
    let scheduled = false;
    function markSection() {
      scheduled = false;
      const offset = narrow.matches ? 80 : 40;
      const atEnd = scrollY + innerHeight >= document.documentElement.scrollHeight - 2;
      const target = atEnd && sections.find(section =>
        section.link.hash === location.hash && section.target.getBoundingClientRect().top >= 0);
      const current = target || sections.filter(section => section.target.getBoundingClientRect().top <= offset).pop() || sections[0];
      if (current === active) return;
      active?.link.removeAttribute("aria-current");
      active = current;
      active?.link.setAttribute("aria-current", "location");
    }
    function fitContents() {
      contents.open = !narrow.matches;
      markSection();
    }
    fitContents();
    narrow.addEventListener("change", fitContents);
    window.addEventListener("scroll", () => {
      if (!scheduled) requestAnimationFrame(markSection);
      scheduled = true;
    }, {passive: true});
    window.addEventListener("load", markSection);
    window.addEventListener("hashchange", markSection);
    document.addEventListener("click", event => {
      if (narrow.matches && contents.open && (!contents.contains(event.target) || event.target.closest("a"))) {
        contents.open = false;
      }
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && narrow.matches && contents.open) {
        contents.open = false;
        contents.querySelector("summary").focus();
      }
    });
  }

  const dialog = document.querySelector(".unit-viewer");
  if (!dialog?.showModal) return;

  const viewport = dialog.querySelector(".viewer-scroll");
  const image = viewport.querySelector("img");
  const zoomOut = dialog.querySelector('[data-zoom="-1"]');
  const zoomIn = dialog.querySelector('[data-zoom="1"]');
  const fit = dialog.querySelector("[data-fit]");
  let scale = 1;

  function zoom(next) {
    const centerX = (viewport.scrollLeft + viewport.clientWidth / 2) / viewport.scrollWidth;
    const centerY = (viewport.scrollTop + viewport.clientHeight / 2) / viewport.scrollHeight;
    scale = Math.min(4, Math.max(1, next));
    image.style.width = scale * 100 + "%";
    zoomOut.disabled = scale === 1;
    zoomIn.disabled = scale === 4;
    fit.disabled = scale === 1;
    dialog.querySelector("[data-pan-hint]").hidden = scale === 1;
    viewport.scrollLeft = centerX * viewport.scrollWidth - viewport.clientWidth / 2;
    viewport.scrollTop = centerY * viewport.scrollHeight - viewport.clientHeight / 2;
  }

  for (const link of document.querySelectorAll(".unit-figure, .lab-diagram[data-diagram-src]")) {
    link.addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const source = link.querySelector("img");
      const src = link.dataset.diagramSrc || source?.src;
      if (!src) return;
      event.preventDefault();
      image.src = src;
      image.alt = link.dataset.diagramAlt || source?.alt || "";
      dialog.querySelector("#diagram-title").textContent = image.alt;
      dialog.showModal();
      history.pushState({unitFigure: true}, "");
      zoom(1);
      // The supplied figures are 760 units wide and centered. Make their labels readable on phones.
      if (viewport.clientWidth < 560) zoom(2);
      viewport.scrollTop = 0;
    });
  }
  zoomOut.addEventListener("click", () => zoom(scale - 0.5));
  zoomIn.addEventListener("click", () => zoom(scale + 0.5));
  fit.addEventListener("click", () => zoom(1));
  window.addEventListener("popstate", () => {
    if (dialog.open) dialog.close();
  });
  dialog.addEventListener("close", () => {
    if (history.state?.unitFigure) history.back();
  });
  dialog.querySelector("[data-close]").addEventListener("click", () => dialog.close());
})();
