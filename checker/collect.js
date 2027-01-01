// Runs inside the page. Reads only: nothing is clicked, typed or submitted.
() => {
  const vw = document.documentElement.clientWidth;
  const text = (el) => (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim();
  const visible = (el) => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== "none" && s.visibility !== "hidden" && r.width > 0 && r.height > 0;
  };
  const describe = (el) => {
    const cls = typeof el.className === "string" ? el.className.trim().split(/\s+/).slice(0, 2).join(".") : "";
    const t = text(el).slice(0, 60);
    return el.tagName.toLowerCase() + (el.id ? "#" + el.id : cls ? "." + cls : "") + (t ? ` "${t}"` : "");
  };
  const inChrome = (el) => !!el.closest("header, footer, nav, aside, #comments, .sidebar, .widget");

  // Content root: the article or main area, so menus do not distort the font checks.
  const root = document.querySelector(".entry-content, article .content, .post-content") ||
    document.querySelector("main, article") || document.body;

  const sizes = (selector) => {
    const out = {};
    root.querySelectorAll(selector).forEach((el) => {
      if (inChrome(el) || !visible(el) || !text(el)) return;
      const px = Math.round(parseFloat(getComputedStyle(el).fontSize));
      (out[px] = out[px] || []).push(text(el).slice(0, 60));
    });
    return out;
  };

  // Elements wider than the screen, ignoring ones inside a scroll/clip box.
  const clipped = (el) => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if (o !== "visible") return true;
    }
    return false;
  };
  const pageScrolls = document.documentElement.scrollWidth > vw + 2;
  const wide = [];
  if (pageScrolls) {
    for (const el of document.body.querySelectorAll("*")) {
      if (wide.length >= 5) break;
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > vw + 2 && visible(el) && !clipped(el) &&
          !wide.some((w) => w.el.contains(el))) wide.push({ el, what: describe(el) });
    }
  }

  const tables = [...root.querySelectorAll("table")].filter(visible).map((t, i) => {
    const rows = [...t.rows];
    const counts = rows.map((r) => [...r.cells].reduce((n, c) => n + (c.colSpan || 1), 0));
    const head = rows[0] ? [...rows[0].cells] : [];
    return {
      n: i + 1,
      overflow: t.getBoundingClientRect().right > vw + 2 && !clipped(t),
      noHeader: rows.length > 2 && !t.querySelector("th") &&
        !head.every((c) => c.querySelector("strong, b") || parseInt(getComputedStyle(c).fontWeight) >= 600),
      emptyHeader: head.length > 1 && head.slice(1).some((c) => !text(c) && !c.querySelector("img, svg, i")),
      ragged: !t.querySelector("[rowspan]") && new Set(counts).size > 1,
      empty: rows.length === 0 || !text(t),
      sample: text(t).slice(0, 60),
    };
  });

  const body = document.body.innerText;
  const leftovers = [];
  const patterns = [
    ["PHP error shown on page", /\b(Fatal error|Warning|Notice|Deprecated|Parse error):\s.{0,120}\.php/],
    ["Database error shown on page", /Error establishing a database connection|WordPress database error/i],
    ["WordPress critical error", /There has been a critical error on (this|your) website/i],
    ["Unprocessed shortcode", /\[\/?(vc_|et_pb|elementor|shortcode|caption|gallery|contact-form|wpforms|su_|table id)[^\]]{0,80}\]/i],
    ["Raw code value shown", /\[object Object\]|\bundefined\b\s*(%|\/mo|\/month)|\$\s?(NaN|undefined|null)\b|\bNaN\s?(%|\/mo)|\{\{\s*[\w.]+\s*\}\}/],
    ["Placeholder text", /lorem ipsum|dolor sit amet/i],
    ["'Not found' text", /\b(value|data|content|result|price) not found\b/i],
    ["HTML tag visible as text", /<\/?(p|div|span|br|strong|h[1-6]|table|ul|li)(\s[^<>]{0,60})?\/?>/i],
  ];
  // Code samples may legitimately contain these strings.
  let scan = body;
  document.querySelectorAll("pre, code").forEach((el) => { scan = scan.split(el.innerText).join(" "); });
  for (const [label, re] of patterns) {
    const m = scan.match(re);
    if (m) leftovers.push({ label, found: m[0].slice(0, 140) });
  }

  const images = [...document.images].filter(visible);
  const meta = (n) => document.querySelector(`meta[name="${n}" i]`)?.content?.trim() || "";

  const badSchema = [];
  document.querySelectorAll('script[type="application/ld+json"]').forEach((s, i) => {
    try { JSON.parse(s.textContent); } catch (e) { badSchema.push(`block ${i + 1}: ${e.message.slice(0, 80)}`); }
  });

  const ctaSelector = 'a[class*="btn" i], a[class*="button" i], a[class*="cta" i], button, .elementor-button';
  const deadButtons = [...document.querySelectorAll(ctaSelector)].filter((el) => {
    if (el.tagName !== "A" || !visible(el)) return false;
    const href = (el.getAttribute("href") || "").trim();
    const isToggle = [...el.attributes].some((a) => /^(data-|aria-(controls|expanded)|onclick)/.test(a.name));
    return !isToggle && (href === "" || href === "#" || href.startsWith("javascript:"));
  }).map(describe);

  return {
    title: document.title.trim(),
    description: meta("description"),
    robots: meta("robots"),
    canonical: document.querySelector('link[rel="canonical"]')?.href || "",
    h1: [...document.querySelectorAll("h1")].map(text),
    textLength: body.length,
    viewportWidth: vw,
    scrollWidth: document.documentElement.scrollWidth,
    wide: wide.map((w) => w.what),
    tables,
    sizes: { h2: sizes("h2"), h3: sizes("h3"), h4: sizes("h4"), li: sizes("li"), p: sizes("p") },
    emptyHeadings: [...root.querySelectorAll("h1, h2, h3, h4")].filter((h) => !text(h) && !h.querySelector("img, svg")).length,
    brokenImages: images.filter((i) => i.complete && i.naturalWidth === 0 && i.currentSrc).map((i) => i.currentSrc),
    noAlt: images.filter((i) => !i.hasAttribute("alt") && i.naturalWidth > 50).length,
    links: [...new Set([...document.querySelectorAll("a[href]")].map((a) => a.href).filter((h) => /^https?:/.test(h)))],
    deadButtons: [...new Set(deadButtons)].slice(0, 5),
    leftovers,
    badSchema,
    words: (root.innerText || "").split(/\s+/).filter(Boolean).length,
    schemaTypes: [...new Set([...document.querySelectorAll('script[type="application/ld+json"]')]
      .flatMap((s) => [...s.textContent.matchAll(/"@type"\s*:\s*"([A-Za-z]+)"/g)].map((m) => m[1])))].sort(),
  };
}
