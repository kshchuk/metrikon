// The full book of the archive. Data: JSON from metrikon/books/album.py
// (sys.inputs "data"); labels from data.t.
// PRIVATE: reproduces private family documents about real people.
#let data = json(sys.inputs.at("data"))
#let t = data.t
#let fmt(s, key, val) = s.replace("{" + key + "}", str(val))

#set document(title: data.archive + (if data.years != "" { ", " + data.years } else { "" }))
#set text(font: ("Libertinus Serif", "DejaVu Serif"), lang: data.lang, size: 10pt)
#set par(justify: true, leading: 0.6em)
#set page(paper: "a4", margin: (inside: 2.2cm, outside: 1.6cm, top: 1.8cm, bottom: 1.8cm))
#show heading.where(level: 1): it => { pagebreak(weak: true); v(2cm); text(size: 22pt, it.body); v(1cm) }
#show heading.where(level: 2): set text(size: 13pt)
#show heading.where(level: 3): it => block(above: 0.8em, below: 0.4em, text(size: 9.5pt, weight: "bold", it.body))

#let pages(ls) = context {
  let ns = ls.map(l => counter(page).at(locate(label(l))).first()).dedup()
  ns.map(n => str(n)).join(", ")
}

// ---------- Title page ----------
#page(numbering: none)[
  #v(5cm)
  #align(center)[
    #text(size: 28pt)[#data.archive] \
    #v(0.4cm)
    #if data.place != "" or data.years != "" {
      text(size: 16pt, (data.place, data.years).filter(x => x != "").join(", "))
    }
    #v(2cm)
    #text(size: 11pt)[
      #fmt(fmt(fmt(t.album_stats, "docs", data.stats.docs), "sheets", data.stats.sheets), "persons", data.stats.persons)
    ]
  ]
  #v(1fr)
  #align(center, text(size: 8pt, fill: gray, t.private_notice))
]

#set page(numbering: "1", footer: context {
  let n = counter(page).get().first()
  align(if calc.even(n) { left } else { right }, text(size: 9pt, str(n)))
})

= #t.about_book

#eval(t.album_intro, mode: "markup")

*#t.caveat* #t.album_caveat

#if data.families.len() > 0 [
= #t.genealogy

#t.genealogy_intro

#for f in data.families {
  block(breakable: false, inset: (y: 3pt), {
    text(weight: "bold", if f.husband != none { f.husband } else { "—" })
    if f.wife != none { [ #t.at("and") ]; text(weight: "bold", f.wife) }
    if f.kids.len() > 0 { linebreak(); h(1.2em); text(size: 9pt, t.children + ": " + f.kids.join("; ")) }
  })
}
]

// ---------- Documents ----------
#for per in data.periods [
  = #per.name #text(size: 14pt, fill: gray)[ #per.years]
  #for d in per.docs [
    #for (k, s) in d.sheets.enumerate() [
      #pagebreak(to: "even", weak: true)
      #if k == 0 [
        #heading(level: 2)[#(if d.year != none { str(d.year) + " — " } else { "" })#d.title] #label(d.label)
        #text(size: 8.5pt, fill: gray)[#d.folder#(if d.sheets.len() > 1 { " · " + fmt(t.sheets_n, "n", d.sheets.len()) })]
      ] else [
        #text(size: 9pt, fill: gray)[#d.title — #fmt(t.sheet_n, "n", k + 1)]
      ]
      #if s.img != none {
        align(center + horizon, image(s.img, width: 100%, height: 88%, fit: "contain"))
      } else {
        align(center + horizon, text(fill: gray, t.no_scan))
      }
      #pagebreak()
      #text(size: 9pt, fill: gray)[#d.title#(if d.sheets.len() > 1 { " — " + fmt(t.sheet_n, "n", k + 1) })]
      // Transcription and translation side by side: easier to compare, and the
      // text spills to a second page less often (which would leave an empty
      // page to keep scans on the left).
      #let tx = if s.lines.len() > 0 [
        === #t.transcription
        #set text(size: 8pt)
        #set par(justify: false, leading: 0.4em)
        // A form or a table is a hundred short cells: a continuous numbered
        // flow, otherwise the sheet stretches over several pages.
        #let flow = s.lines.len() > 60
        #for (i, l) in s.lines.enumerate() [
          #text(fill: gray)[#(i + 1).] #l.t#(if l.h { text(fill: rgb("#2a7a2a"))[ ✓] })#(if flow [ ] else [ \ ])
        ]
      ]
      #let tl = if s.tr != none [
        === #t.translation_head
        #set text(size: 8.8pt)
        #set par(leading: 0.5em)
        #s.tr
      ]
      #if tx != none and tl != none {
        grid(columns: (1fr, 1.15fr), column-gutter: 14pt, tx, tl)
      } else if tx != none { tx } else if tl != none { tl }
      #if k == d.sheets.len() - 1 and (d.persons.len() > 0 or d.places.len() > 0 or d.year_note != none) [
        === #t.note
        #set text(size: 9pt)
        #if d.persons.len() > 0 [#t.mentioned: #d.persons.map(p => p.name + " (" + p.role + ")").join("; "). ]
        #if d.places.len() > 0 [#t.places: #d.places.join(", "). ]
        #if d.year_note != none [#d.year_note.]
      ]
    ]
  ]
]

// ---------- Indexes ----------
#if data.persons.len() > 0 [
= #t.index_persons
#set text(size: 8.5pt)
#columns(2)[
  #for p in data.persons [
    #p.name#(if p.detail != "" { " (" + p.detail + ")" }) — #pages(p.docs) \
  ]
]
]

#if data.places.len() > 0 [
= #t.index_places
#set text(size: 8.5pt)
#columns(2)[
  #for p in data.places [
    #p.name — #pages(p.docs) \
  ]
]
]
