// Documentary book of a lineage. Data: JSON from metrikon/books/lineage_books.py
// (sys.inputs "data"); labels from data.t. Same design as the person books.
// PRIVATE: the book describes real, possibly living people.
#let data = json(sys.inputs.at("data"))
#let t = data.t

#let ink = rgb("#2b2118")
#let accent = rgb("#8a5a2b")
#let muted = rgb("#7d7064")
#let rule-c = rgb("#c9b48f")
#let paper = rgb("#fbf7ee")
#let roman = ("", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")

#set document(title: data.title + " — " + t.documentary_history, author: data.archive)
#set page(paper: "a5", fill: paper, margin: (inside: 1.9cm, outside: 1.5cm, top: 1.7cm, bottom: 1.8cm))
#set text(font: ("Libertinus Serif", "DejaVu Serif"), size: 10.5pt, fill: ink, lang: data.lang)
#set par(justify: true, leading: 0.7em, spacing: 0.75em, first-line-indent: (amount: 1.1em, all: false))

#let ornament = align(center, box(width: 45%, {
  line(length: 100%, stroke: 0.5pt + rule-c)
  v(-0.62em)
  align(center, box(fill: paper, inset: (x: 4pt), text(fill: accent, size: 9pt)[❦]))
}))
#let kicker(s) = text(size: 8pt, tracking: 0.15em, fill: accent, upper(s))
#let dropcap(p) = {
  let cs = p.clusters()
  par(first-line-indent: 0pt)[#text(size: 2.3em, fill: accent, baseline: 0.12em, cs.first())#cs.slice(1).join()]
}
#let paras(ps, cap: true) = for (k, p) in ps.enumerate() {
  if k == 0 and cap and p.len() > 1 { dropcap(p) } else { par(p) }
}

// ---------- Title page ----------
#page(numbering: none, margin: (x: 1.6cm, top: 2.2cm, bottom: 1.6cm))[
  #align(center)[
    #text(size: 9pt, tracking: 0.12em, fill: muted,
      upper(data.archive + (if data.place != "" { " · " + data.place } else { "" })))
    #v(2.4cm)
    #text(size: 13pt, fill: accent, style: "italic")[#t.lineage_kicker]
    #v(0.1cm)
    #text(size: 34pt)[#data.surname]
    #v(0.5cm)
    #ornament
    #v(0.3cm)
    #text(size: 11pt, fill: muted, style: "italic")[#t.documentary_history]
    #if data.years != "" {
      v(0.2cm)
      text(size: 10pt, fill: muted, data.years)
    }
  ]
  #v(1fr)
  #align(center, text(size: 8.5pt, fill: muted, data.stats))
]

#set page(
  header: context {
    let n = counter(page).get().first()
    if n > 1 {
      align(center, text(size: 7.5pt, tracking: 0.1em, fill: muted, upper(data.title)))
      v(-0.4em)
      line(length: 100%, stroke: 0.3pt + rule-c)
    }
  },
  footer: context {
    let n = counter(page).get().first()
    align(if calc.even(n) { left } else { right }, text(size: 8pt, fill: muted, str(n)))
  },
)

// ---------- Contents ----------
#page[
  #kicker(t.contents)
  #v(0.3em)
  #line(length: 30%, stroke: 0.6pt + accent)
  #v(0.6em)
  #set text(size: 9.5pt)
  #outline(title: none, depth: 2, indent: 1em)
]

#show heading.where(level: 1): it => it.body
#show heading.where(level: 2): it => it.body
#let part(s) = {
  pagebreak(weak: true)
  v(2.2cm)
  align(center, {
    heading(level: 1, outlined: true, bookmarked: true, text(size: 20pt, weight: "regular", s))
    v(0.3cm)
    ornament
  })
  v(0.8cm)
}

// ---------- Prologue ----------
#if data.prologue.len() > 0 {
  part(t.prologue)
  for s in data.prologue {
    block(above: 1.4em, below: 0.7em, breakable: false, {
      set par(first-line-indent: 0pt)
      text(size: 13pt, s.title)
      v(0.15em)
      line(length: 25%, stroke: 0.6pt + accent)
    })
    paras(s.paras)
  }
}

// ---------- Generations ----------
#for g in data.generations {
  part(if g.n > 0 { t.generation.replace("{n}", roman.at(calc.min(g.n, 10))) } else { t.other_members })
  for p in g.persons {
    block(above: 1.8em, below: 0.6em, breakable: false, {
      set par(first-line-indent: 0pt)
      heading(level: 2, outlined: true, bookmarked: true,
        text(size: 15pt, weight: "regular", p.name))
      if p.life != "" { h(0.5em); text(size: 10pt, style: "italic", fill: accent, p.life) }
      if p.rel != "" { linebreak(); text(size: 8.5pt, fill: muted, p.rel) }
      v(0.15em)
      line(length: 25%, stroke: 0.6pt + accent)
    })
    if p.sections.len() == 0 {
      text(size: 9.5pt, fill: muted, style: "italic", t.almost_silent)
    }
    for (k, s) in p.sections.enumerate() {
      if p.sections.len() > 1 {
        block(above: 0.9em, below: 0.4em, text(size: 10pt, style: "italic", fill: accent, s.title))
      }
      paras(s.paras, cap: k == 0)
    }
    if p.has_book {
      block(above: 0.6em, text(size: 8pt, fill: muted, style: "italic", t.has_book))
    }
  }
}

// ---------- Family trees ----------
#if data.trees.len() > 0 {
  part(t.family_trees)
  for tr in data.trees {
    let w = tr.w * 1pt
    let h = tr.h * 1pt
    if w <= 11.6cm and h <= 16cm {
      block(breakable: false, above: 1.2em, {
        text(size: 10pt, weight: "bold", tr.title)
        v(0.15cm)
        image(tr.svg, width: w)
      })
    } else {
      page(flipped: true, margin: (x: 1cm, top: 0.9cm, bottom: 1.1cm), {
        text(size: 10pt, weight: "bold", tr.title)
        v(0.15cm)
        align(center, image(tr.svg, width: w * calc.min(1, 18.6cm / w, 11.4cm / h)))
      })
    }
  }
}

// ---------- Colophon ----------
#pagebreak(weak: true)
#v(1fr)
#ornament
#v(0.3cm)
#text(size: 7.8pt, fill: muted)[#data.colophon]
