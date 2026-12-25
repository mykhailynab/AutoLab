"use strict";
/* A small Markdown renderer: headings, paragraphs, nested lists, tables, code, quotes, links, images, emphasis.
   Everything is escaped first, so text in a document can never become markup or script. */
const esc = s => String(s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

function resolvePath(base, rel) {
  if (rel.startsWith("/")) return rel;
  const out = base.split("/");
  for (const p of rel.split("/")) { if (p === "..") out.pop(); else if (p && p !== ".") out.push(p); }
  return out.join("/");
}
const fileURL = p => "/file?p=" + encodeURIComponent(p);

function mdInline(src, base) {
  const keep = [];
  const hold = html => `\u0001${keep.push(html) - 1}\u0002`;
  const target = t => {
    let u = t.trim().replace(/^<|>$/g, "").replace(/\s+"[^"]*"$/, "");
    try { u = decodeURI(u); } catch (e) { /* not encoded */ }
    return u;
  };
  let s = src.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, (m, t, c) => hold(`<code>${esc(c.trim())}</code>`));
  s = s.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (m, alt, t) => {
    const u = target(t), web = /^https?:/.test(u), src = web ? u : fileURL(resolvePath(base, u));
    return hold(`<a class="zoom" href="${esc(src)}" target="_blank" rel="noopener"><img loading="lazy" alt="${esc(alt)}" src="${esc(src)}"></a>`);
  });
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+(?:\s+"[^"]*")?)\)/g, (m, text, t) => {
    const u = target(t);
    if (/^https?:\/\//.test(u)) return hold(`<a href="${esc(u)}" target="_blank" rel="noopener">`) + text + hold("</a>");
    if (u.startsWith("#") || /^[a-z]+:/i.test(u)) return text;
    const p = resolvePath(base, u.split("#")[0]);
    return (/\.md$/i.test(p) ? hold(`<a href="${esc(fileURL(p))}" data-md="${esc(p)}">`)
                             : hold(`<a href="${esc(fileURL(p))}" target="_blank" rel="noopener">`)) + text + hold("</a>");
  });
  s = esc(s)
    .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^\w*])\*(?=[^\s*])([^*]*?[^\s*])\*(?![\w*])/g, "$1<em>$2</em>")
    .replace(/(^|[^\w])_(?=[^\s_])([^_]*?[^\s_])_(?!\w)/g, "$1<em>$2</em>")
    .replace(/~~(\S[\s\S]*?)~~/g, "<del>$1</del>");
  while (/\u0001\d+\u0002/.test(s)) s = s.replace(/\u0001(\d+)\u0002/g, (m, i) => keep[+i]);
  return s;
}

function mdCells(line) {
  const s = line.trim().replace(/^\|/, "").replace(/\|$/, ""), out = [];
  let cur = "", code = false;
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" && s[i + 1] === "|") { cur += "|"; i++; }
    else if (s[i] === "|" && !code) { out.push(cur); cur = ""; }
    else { if (s[i] === "`") code = !code; cur += s[i]; }
  }
  return [...out, cur].map(c => c.trim());
}

function md(text, base) {
  const lines = String(text).replace(/\r/g, "").replace(/<!--[\s\S]*?-->/g, "").replace(/\t/g, "    ").split("\n");
  const indent = l => l.match(/^ */)[0].length;
  const LIST = /^( *)([-*+]|\d+[.)])\s+(.*)$/;
  const isTable = i => /\|/.test(lines[i] || "") && /^ *\|?[\s:|-]*-[\s:|-]*$/.test(lines[i + 1] || "") && /\|/.test(lines[i + 1] || "");
  function blocks(lines_, top) {
    const saved = lines.splice(0, lines.length, ...lines_);
    let out = "", i = 0;
    while (i < lines.length) {
      const l = lines[i];
      let m;
      if (!l.trim()) { i++; continue; }
      if ((m = l.match(/^ *(```+|~~~+)\s*(\S*)/))) {
        const buf = [], pad = indent(l);
        for (i++; i < lines.length && !lines[i].trim().startsWith(m[1]); i++) buf.push(lines[i].slice(Math.min(pad, indent(lines[i]))));
        i++;
        out += `<pre tabindex="0"><code>${esc(buf.join("\n"))}</code></pre>`;
      } else if ((m = l.match(/^ {0,3}(#{1,6})\s+(.*?)\s*#*$/))) {
        const n = Math.min(m[1].length + 2, 6);
        out += `<h${n}>${mdInline(m[2], base)}</h${n}>`; i++;
      } else if (/^ {0,3}([-*_])( *\1){2,} *$/.test(l)) { out += "<hr>"; i++; }
      else if (isTable(i)) {
        const head = mdCells(l), body = [];
        for (i += 2; i < lines.length && /\|/.test(lines[i]) && lines[i].trim(); i++) body.push(mdCells(lines[i]));
        out += `<div class="scroll" tabindex="0"><table><thead><tr>${head.map(c => `<th scope="col">${mdInline(c, base)}</th>`).join("")}</tr></thead><tbody>`
          + body.map(r => `<tr>${head.map((_, k) => `<td>${mdInline(r[k] || "", base)}</td>`).join("")}</tr>`).join("") + "</tbody></table></div>";
      } else if (/^ {0,3}>/.test(l)) {
        const buf = [];
        for (; i < lines.length && /^ {0,3}>/.test(lines[i]); i++) buf.push(lines[i].replace(/^ {0,3}> ?/, ""));
        out += `<blockquote>${blocks(buf)}</blockquote>`;
      } else if ((m = l.match(LIST))) {
        const pad = m[1].length, ordered = /\d/.test(m[2]), its = [];
        while (i < lines.length) {
          const k = lines[i].match(LIST);
          if (!k || k[1].length > pad + 1 || k[1].length < pad || /\d/.test(k[2]) !== ordered) break;
          const inner = pad + k[2].length + 1, buf = [k[3]];
          for (i++; i < lines.length; i++) {
            const x = lines[i];
            if (!x.trim()) { if (lines[i + 1] !== undefined && indent(lines[i + 1]) >= inner && lines[i + 1].trim()) { buf.push(""); continue; } break; }
            if (indent(x) >= Math.min(inner, pad + 2)) buf.push(x.slice(Math.min(indent(x), inner)));
            else if (LIST.test(x) || /^ {0,3}(#|>|```)/.test(x)) break;
            else buf.push(x.trim());
          }
          while (i < lines.length && !lines[i].trim() && (lines[i + 1] || "").match(LIST) && (lines[i + 1] || "").match(LIST)[1].length === pad) i++;
          its.push(blocks(buf).replace(/^<p>([\s\S]*?)<\/p>/, "$1"));
        }
        const start = ordered ? ` start="${parseInt(m[2])}"` : "";
        out += `<${ordered ? "ol" + start : "ul"}>${its.map(x => `<li>${x}</li>`).join("")}</${ordered ? "ol" : "ul"}>`;
      } else {
        const buf = [l.trim()];
        for (i++; i < lines.length && lines[i].trim() && !/^ {0,3}(#{1,6}\s|>|```)/.test(lines[i]) && !LIST.test(lines[i]) && !isTable(i); i++) buf.push(lines[i].trim());
        out += `<p>${mdInline(buf.join("\n"), base)}</p>`;
      }
    }
    lines.splice(0, lines.length, ...saved);
    return out;
  }
  return blocks(lines.slice());
}
if (typeof module !== "undefined") module.exports = {md, mdInline, resolvePath};
