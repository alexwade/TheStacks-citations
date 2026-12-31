/**
 * Citing-publications widget for The Stacks.
 *
 * Drop-in, no dependencies, no build step:
 *
 *   <div id="citing-publications"></div>
 *   <script src="/js/citing-publications.js"
 *           data-base="/data/citations"></script>
 *
 * The DOI is taken from, in order: the mount element's `data-doi`, the script
 * tag's `data-doi`, then the page's own metadata (`citation_doi`,
 * `DC.identifier`, or a JSON-LD @id). That last path means the widget usually
 * needs no configuration at all — it reads the DOI the page already declares.
 *
 * Renders nothing when there are no citations: an empty "Show citing
 * publications" control is worse than silence, because it reads as a failure.
 *
 * Also exposes a programmatic API, which a single-page app needs — The Stacks
 * is a Vite build, so a client-side route change swaps the article without ever
 * firing DOMContentLoaded again:
 *
 *   window.CitingPublications.mount(el, doi, baseUrl)   // render into el
 *   window.CitingPublications.init()                    // re-run auto-discovery
 */
(function () {
  "use strict";

  // Source registry — short label, full name, and colour for each harvester.
  // One definition drives the badges, the filter list and the footer, so a new
  // source is added here and nowhere else. Colours are chosen to stay distinct
  // in both themes and for the common forms of colour blindness (they differ in
  // lightness as well as hue, so the badges are not hue-only signals).
  var SOURCES = {
    "data-citation-corpus": { label: "mdc",   name: "Make Data Count Data Citation Corpus", hue: 262 },
    "openalex":             { label: "oa",    name: "OpenAlex",                             hue: 205 },
    "opencitations":        { label: "oc",    name: "OpenCitations",                        hue: 150 },
    "europepmc":            { label: "epmc",  name: "Europe PMC",                           hue: 25  },
    "datacite-events":      { label: "dc",    name: "DataCite Event Data",                  hue: 340 },
    "crossref":             { label: "cr",    name: "Crossref",                             hue: 48  },
    // Scholar edges come from per-work Publish or Perish exports and are
    // resolved to DOIs by title, so their provenance is softer than the
    // DOI-matched sources. Hue 99 sits in the widest gap in the palette
    // (48→150) and is the furthest of the candidates from every other badge.
    "google-scholar":       { label: "gs",    name: "Google Scholar (via Publish or Perish)", hue: 99 },
    // The same Scholar data fetched through SerpApi (experiment; see SERPAPI.md).
    // A separate id rather than a source_ref on google-scholar, so an edge both
    // routes found shows both badges. Hue 301 sits mid-way in the 262→340 gap,
    // the widest left in the palette, and well away from gs's 99.
    "google-scholar-serpapi": { label: "gs-api", name: "Google Scholar (via SerpApi)", hue: 301 }
  };

  function sourceMeta(id) {
    return SOURCES[id] || { label: id.slice(0, 4), name: id, hue: 0 };
  }

  var script = document.currentScript;
  var BASE = (script && script.dataset.base) || "/data/citations";
  var MOUNT_ID = (script && script.dataset.mount) || "citing-publications";

  function findDoi(mount) {
    if (mount && mount.dataset.doi) return mount.dataset.doi;
    if (script && script.dataset.doi) return script.dataset.doi;
    var names = ["citation_doi", "DC.identifier", "dc.identifier", "doi"];
    for (var i = 0; i < names.length; i++) {
      var m = document.querySelector('meta[name="' + names[i] + '"]');
      if (m && m.content) return m.content;
    }
    var ld = document.querySelector('script[type="application/ld+json"]');
    if (ld) {
      try {
        var d = JSON.parse(ld.textContent);
        var id = d["@id"] || d.identifier || (d.mainEntity && d.mainEntity["@id"]);
        if (id) return id;
      } catch (e) { /* malformed JSON-LD is not our problem to report */ }
    }
    return null;
  }

  // Must match export.py's fname(): lowercase, bare DOI, "/" -> "_".
  function normalise(doi) {
    return String(doi || "")
      .trim()
      .replace(/^https?:\/\/(dx\.)?doi\.org\//i, "")
      .replace(/^doi:\s*/i, "")
      .replace(/[.,;/\s]+$/, "")
      .toLowerCase();
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function authorList(authors) {
    if (!authors || !authors.length) return "";
    var names = authors.map(function (a) {
      var fam = a.family || "", giv = a.given || "";
      var initials = giv.split(/[\s.]+/).filter(Boolean)
                        .map(function (p) { return p[0] + "."; }).join(" ");
      return esc(initials ? initials + " " + fam : fam);
    });
    // Long author lists dominate the card; abbreviate rather than truncate the
    // title, which is what a reader actually scans for.
    if (names.length > 6) return names.slice(0, 5).join(", ") + ", et al.";
    return names.join(", ");
  }

  function badges(sources) {
    if (!sources || !sources.length) return "";
    return '<span class="cp-badges">' + sources.map(function (s) {
      var m = sourceMeta(s);
      return '<span class="cp-badge" data-source="' + esc(s) + '" title="' + esc(m.name) +
             '" style="--cp-badge-hue:' + m.hue + '">' + esc(m.label) + "</span>";
    }).join("") + "</span>";
  }

  function render(mount, data) {
    var n = data.count || 0;
    if (!n) return;                       // silence, not an empty disclosure

    var details = document.createElement("details");
    details.className = "cp-details";

    var summary = document.createElement("summary");
    summary.className = "cp-summary";
    summary.innerHTML =
      '<span class="cp-summary-text">Show citing publications</span>' +
      '<span class="cp-count">' + n + "</span>";
    details.appendChild(summary);

    var list = document.createElement("ol");
    list.className = "cp-list";

    data.citations.forEach(function (c) {
      var li = document.createElement("li");
      li.className = "cp-item";
      // the sources travel on the element so filtering needs no re-render
      li.setAttribute("data-sources", (c.sources || []).join(" "));
      var meta = [c.container, c.year].filter(Boolean).map(esc).join(", ");
      var authors = authorList(c.authors);
      li.innerHTML =
        '<a class="cp-title" href="' + esc(c.url) + '" rel="noopener">' +
          (esc(c.title) || esc(c.doi)) + "</a>" +
        (authors ? '<div class="cp-authors">' + authors + "</div>" : "") +
        (meta ? '<div class="cp-meta">' + meta + "</div>" : "") +
        '<div class="cp-doi"><a href="https://doi.org/' + esc(c.doi) + '" rel="noopener">' +
          esc(c.doi) + "</a>" + badges(c.sources) + "</div>";
      list.appendChild(li);
    });

    details.appendChild(list);

    var foot = document.createElement("div");
    foot.className = "cp-foot";
    var srcs = {};
    data.citations.forEach(function (c) {
      (c.sources || []).forEach(function (s) { srcs[s] = true; });
    });
    // Names come from the SOURCES registry, not a second hardcoded map — an
    // earlier duplicate here is why `openalex` and `europepmc` printed raw.
    var names = Object.keys(srcs).sort().map(function (s) { return sourceMeta(s).name; });
    foot.textContent = names.length
      ? "Sources: " + names.join(" · ") + ". Updated " + (data.generated || "")
      : "Updated " + (data.generated || "");
    details.appendChild(foot);

    details.addEventListener("toggle", function () {
      if (details.open && typeof mount.dispatchEvent === "function") {
        mount.dispatchEvent(new CustomEvent("citing-publications:open",
          { bubbles: true, detail: { doi: data.doi, count: n } }));
      }
    });

    mount.appendChild(details);
    mount.setAttribute("data-citation-count", n);
  }

  /**
   * Show only citations reported by at least one ENABLED source.
   *
   * Filtering hides list items rather than re-fetching: the payload already
   * carries every source per citation, so this is a pure view operation. The
   * count chip follows the visible set, because a chip reading 8 above a list
   * of 3 is worse than no chip at all.
   *
   * `enabled` is an array of source ids, or null to show everything.
   */
  function filter(el, enabled) {
    if (!el) return 0;
    var details = el.querySelector(".cp-details");
    if (!details) return 0;
    var items = details.querySelectorAll(".cp-item");
    var shown = 0;
    for (var i = 0; i < items.length; i++) {
      var srcs = (items[i].getAttribute("data-sources") || "").split(" ").filter(Boolean);
      var keep = !enabled || srcs.some(function (s) { return enabled.indexOf(s) !== -1; });
      items[i].hidden = !keep;
      if (keep) shown++;
    }
    var chip = details.querySelector(".cp-count");
    if (chip) chip.textContent = shown;
    // An all-filtered-out list looks broken without a word of explanation.
    var empty = details.querySelector(".cp-empty");
    if (!empty) {
      empty = document.createElement("p");
      empty.className = "cp-empty";
      empty.textContent = "No citations from the selected sources.";
      var list = details.querySelector(".cp-list");
      if (list) list.parentNode.insertBefore(empty, list.nextSibling);
    }
    empty.hidden = shown > 0;
    details.classList.toggle("cp-filtered", !!enabled);
    return shown;
  }

  function mount(el, doi, base) {
    if (!el || !doi) return Promise.resolve(null);
    var root = (base || BASE).replace(/\/+$/, "");
    var url = root + "/" + encodeURIComponent(normalise(doi).replace(/\//g, "_")) + ".json";

    // Clear first so a re-mount (SPA route change, demo picker) replaces the
    // previous render rather than appending a second disclosure.
    el.innerHTML = "";
    el.removeAttribute("data-citation-count");

    return fetch(url, { credentials: "omit" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) render(el, d); return d; })
      .catch(function () { return null; });   // a missing file means no known citations
  }

  function init() {
    var el = document.getElementById(MOUNT_ID);
    if (!el) return Promise.resolve(null);
    var doi = findDoi(el);
    if (!doi) return Promise.resolve(null);   // nothing to look up; stay invisible
    return mount(el, doi, BASE);
  }

  window.CitingPublications = {
    mount: mount,
    init: init,
    filter: filter,
    sources: SOURCES,
    sourceMeta: sourceMeta
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
