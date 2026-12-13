// Documentary book about one person. Data: JSON from metrikon/books/person_books.py
// (sys.inputs "data"); every label comes from data.t (metrikon/books/labels.py).
// PRIVATE: the book describes a real, possibly living person.
#let data = json(sys.inputs.at("data"))
#let t = data.t

#let ink = rgb("#2b2118")
#let accent = rgb("#8a5a2b")
#let muted = rgb("#7d7064")
#let rule-c = rgb("#c9b48f")
#let paper = rgb("#fbf7ee")

#set document(title: data.name + " — " + t.documentary_history, author: data.archive)
#set page(paper: "a5", fill: paper,
  margin: (inside: 1.9cm, outside: 1.5cm, top: 1.7cm, bottom: 1.8cm))
#set text(font: ("Libertinus Serif", "DejaVu Serif"), size: 10.5pt, fill: ink, lang: data.lang)
#set par(justify: true, leading: 0.7em, spacing: 0.75em, first-line-indent: (amount: 1.1em, all: false))

#let ornament = align(center, box(width: 45%, {
  line(length: 100%, stroke: 0.5pt + rule-c)
  v(-0.62em)
  align(center, box(fill: paper, inset: (x: 4pt), text(fill: accent, size: 9pt)[❦]))
}))
#let kicker(s) = text(size: 8pt, tracking: 0.15em, fill: accent, upper(s))
#let section-head(k, title) = block(below: 0.9em, {
  set par(first-line-indent: 0pt)
  kicker(k)
  v(0.1em)
  text(size: 15pt, title)
  v(0.2em)
  line(length: 30%, stroke: 0.6pt + accent)
})

// ---------- Title page ----------
#page(numbering: none, margin: (x: 1.6cm, top: 1.8cm, bottom: 1.6cm))[
  #align(center)[
    #text(size: 9pt, tracking: 0.12em, fill: muted,
      upper(data.archive + (if data.place != "" { " · " + data.place } else { "" })))
    #v(1.1cm)
    #text(size: 27pt, fill: ink)[#data.name]
    #v(0.25cm)
    #if data.life != "" { text(size: 13pt, style: "italic", fill: accent, data.life) }
    #v(0.5cm)
    #ornament
    #v(0.3cm)
    #text(size: 11pt, fill: muted, style: "italic")[#t.documentary_history]
  ]
  #v(0.8cm)
  #if data.front != none {
    align(center, block(stroke: 0.6pt + rule-c, inset: 4pt, fill: white,
      image(data.front.img, height: 8.2cm, fit: "contain")))
    v(0.15cm)
    align(center, text(size: 8pt, fill: muted, style: "italic", data.front.caption))
  }
  #v(1fr)
  #align(center, text(size: 8.5pt, fill: muted)[#data.stats])
]

// ---------- Running heads ----------
#set page(
  header: context {
    let n = counter(page).get().first()
    if n > 1 {
      align(center, text(size: 7.5pt, tracking: 0.1em, fill: muted, upper(data.name)))
      v(-0.4em)
      line(length: 100%, stroke: 0.3pt + rule-c)
    }
  },
  footer: context {
    let n = counter(page).get().first()
    align(if calc.even(n) { left } else { right }, text(size: 8pt, fill: muted, str(n)))
  },
)

// ---------- A chapter of the life story: drop cap, rule ----------
#let chapter(i, title, paras) = {
  block(above: 1.6em, below: 0.9em, breakable: false, {
    set par(first-line-indent: 0pt)
    kicker(t.chapter.replace("{n}", str(i)))
    v(0.1em)
    text(size: 15pt, fill: ink, title)
    v(0.2em)
    line(length: 30%, stroke: 0.6pt + accent)
  })
  for (k, p) in paras.enumerate() {
    if k == 0 and p.len() > 1 {
      let cs = p.clusters()
      par(first-line-indent: 0pt)[#text(size: 2.3em, fill: accent, baseline: 0.12em, cs.first())#cs.slice(1).join()]
    } else {
      par(p)
    }
  }
}

// A quotation from a document between chapters
#let quote-doc(q) = block(above: 1.3em, below: 1.3em, inset: (left: 12pt, y: 4pt),
  stroke: (left: 2pt + rule-c), {
    text(style: "italic", size: 10pt, fill: ink)["#q.text"]
    linebreak()
    text(size: 8pt, fill: muted)[— #q.src]
  })

// ---------- Life story ----------
#v(0.4cm)
#for (i, s) in data.sections.enumerate() {
  chapter(i + 1, s.title, s.paras)
  if i < data.quotes.len() { quote-doc(data.quotes.at(i)) }
}
#v(0.8cm)
#ornament

// ---------- Family ----------
#if data.family_svg != none {
  pagebreak(weak: true)
  section-head(t.family, t.family_circle)
  let w = data.family_w * 1pt
  align(center, image(data.family_svg, width: calc.min(1, 11.4cm / w, 15cm / (data.family_h * 1pt)) * w))
}

// ---------- Chronology ----------
#if data.timeline.len() > 0 {
  pagebreak(weak: true)
  section-head(t.chronology, t.life_in_documents)
  set par(justify: false, first-line-indent: 0pt)
  grid(columns: (3.2em, 0.9em, 1fr), row-gutter: 0.55em,
    ..data.timeline.map(e => (
      align(right, text(weight: "bold", fill: accent, size: 9.5pt, e.date)),
      align(center, text(fill: rule-c, size: 9pt)[●]),
      text(size: 9.5pt)[#e.type#if e.doc != "" [ · #text(fill: muted, style: "italic", e.doc)]],
    )).flatten())
}

// ---------- Documents ----------
#if data.docs.len() > 0 {
  pagebreak(weak: true)
  section-head(t.documents, t.from_archive)
  for d in data.docs {
    block(breakable: false, above: 1.2em, {
      text(weight: "bold", size: 10pt, d.title)
      text(size: 9pt, fill: muted)[ · #d.year · #d.roles]
      if d.img != none {
        v(0.2em)
        align(center, block(stroke: 0.5pt + rule-c, inset: 3pt, fill: white,
          image(d.img, width: 100%, height: 9.5cm, fit: "contain")))
      }
    })
    if d.tr != "" {
      block(above: 0.4em, inset: (x: 6pt), {
        set text(size: 8.5pt)
        set par(first-line-indent: 0pt, leading: 0.55em)
        text(fill: accent, size: 7.5pt, tracking: 0.1em, upper(t.translation))
        h(0.4em)
        d.tr
      })
    }
  }
}

// ---------- Sources and colophon ----------
#pagebreak(weak: true)
#block(below: 0.9em, {
  set par(first-line-indent: 0pt)
  kicker(t.sources)
  v(0.2em)
  line(length: 30%, stroke: 0.6pt + accent)
})
#set par(first-line-indent: 0pt, justify: false)
#set text(size: 8.5pt)
#for s in data.sources [• #s \ ]
#v(1fr)
#ornament
#v(0.3cm)
#text(size: 7.8pt, fill: muted)[#data.colophon]
