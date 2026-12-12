import SwiftUI
import MapKit

/// The parcel card: title, facts, photos, upkeep score, news, auditor pages, every field.
struct RecordView: View {
    @Environment(AppModel.self) private var model
    var record: ParcelRecord

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            header
            if let p = model.detailsProgress { ProgressCard(title: "Reading the auditor's site", progress: p) }
            if let e = model.detailsError { Notice(text: "Auditor pages: \(e)", kind: .warning) }
            ScoreCard(record: record)
            PhotosStrip(record: record)
            FactsGrid(facts: record.facts)
            if !record.links.isEmpty { LinksRow(links: record.links) }
            NewsSection(record: record)
            CallsSection(record: record)
            if let d = model.details { DetailsSections(details: d) }
            ForEach(record.attributeTables, id: \.key) { t in
                SectionBox(title: t.title) { TableView(headers: t.headers, rows: t.rows) }
            }
            AllFields(record: record)
            if let a = record.source.attribution, !a.isEmpty {
                Text(a).font(.caption2).foregroundStyle(.tertiary).padding(.top, 4)
            }
        }
    }

    private var header: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                Text(record.title).font(.title2.weight(.bold)).textCase(.uppercase).lineLimit(3)
                HStack(spacing: 8) {
                    if let apn = record.apn {
                        Text("APN \(apn)").font(.caption.weight(.semibold)).padding(.horizontal, 9).padding(.vertical, 4)
                            .background(Color.orange.opacity(0.22), in: .capsule)
                    }
                    Text(record.source.name).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }
            Spacer(minLength: 0)
            if let logo = model.logo, let rel = logo.image, let url = model.api.logoImageURL(rel) {
                AsyncImage(url: url) { phase in
                    if case .success(let img) = phase {
                        img.resizable().scaledToFit()
                            .frame(width: 44, height: 44)
                            .padding(6)
                            .background(.white, in: .rect(cornerRadius: 12))
                            .accessibilityLabel(logo.label ?? "Owner logo")
                    }
                }
            }
            Button { model.clear() } label: { Image(systemName: "xmark") }
                .buttonStyle(.glass)
                .controlSize(.small)
                .accessibilityLabel("Clear selection")
        }
    }
}

// MARK: - Facts

struct FactsGrid: View {
    var facts: [(key: String, label: String, value: String)]
    private let columns = [GridItem(.adaptive(minimum: 150), spacing: 8)]

    var body: some View {
        if !facts.isEmpty {
            LazyVGrid(columns: columns, alignment: .leading, spacing: 8) {
                ForEach(facts, id: \.key) { f in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(f.label).font(.caption2.weight(.semibold)).textCase(.uppercase).foregroundStyle(.secondary)
                        Text(f.value).font(.subheadline.weight(.medium)).lineLimit(4)
                    }
                    .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                    .background(.fill.tertiary, in: .rect(cornerRadius: 14))
                    .gridCellColumns(ParcelRecord.wideKeys.contains(f.key) ? 2 : 1)
                }
            }
        }
    }
}

struct LinksRow: View {
    var links: [WebLink]
    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(links, id: \.url) { l in
                    if let u = URL(string: l.url) {
                        Link(destination: u) { Label(l.label, systemImage: "arrow.up.right.square") }
                            .buttonStyle(.glass)
                            .controlSize(.small)
                    }
                }
            }
        }
    }
}

// MARK: - Photos

struct PhotosStrip: View {
    @Environment(AppModel.self) private var model
    var record: ParcelRecord

    private var urls: [(URL, String)] {
        var out: [(URL, String)] = []
        for p in model.details?.photos ?? [] { out.append((model.api.photoFetchURL(source: record.source.id, photo: p.url), p.label)) }
        if model.capabilities.streetview, let c = record.center { out.append((model.api.streetViewURL(c), "Street View")) }
        for p in record.photos { if let u = URL(string: p.url) { out.append((u, p.label)) } }
        if let a = model.api.aerialURL(for: record) { out.append((a, "Aerial · Esri")) }
        return out
    }

    var body: some View {
        let items = urls
        if !items.isEmpty || model.lookAroundScene != nil {
            VStack(alignment: .leading, spacing: 6) {
                SectionTitle("Photos")
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 10) {
                        if let scene = model.lookAroundScene {
                            VStack(alignment: .leading, spacing: 4) {
                                LookAroundPreview(initialScene: scene)
                                    .frame(width: 240, height: 150)
                                    .clipShape(.rect(cornerRadius: 14))
                                Text("Look Around · Apple Maps").font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                        ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                            VStack(alignment: .leading, spacing: 4) {
                                AsyncImage(url: item.0) { phase in
                                    switch phase {
                                    case .success(let img): img.resizable().scaledToFill()
                                    case .failure: Image(systemName: "photo").font(.title).foregroundStyle(.tertiary)
                                    default: ProgressView()
                                    }
                                }
                                .frame(width: 220, height: 150)
                                .clipShape(.rect(cornerRadius: 14))
                                .background(.fill.tertiary, in: .rect(cornerRadius: 14))
                                Text(item.1).font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                    }
                }
                .scrollClipDisabled()
            }
        }
    }
}

// MARK: - Score

struct ScoreCard: View {
    @Environment(AppModel.self) private var model
    var record: ParcelRecord
    @State private var showFactors = false

    private static let bandColors: [Color] = [.green, Color(red: 0.55, green: 0.75, blue: 0.2), .yellow, .orange, .red]

    var body: some View {
        if let p = model.scoreProgress {
            ProgressCard(title: "Upkeep score", progress: p)
        } else if let e = model.scoreError {
            Notice(text: "Upkeep score: \(e)", kind: .warning)
        } else if let s = model.score {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline) {
                    Text("Upkeep score").font(.subheadline.weight(.semibold))
                    Spacer()
                    if s.insufficient == true {
                        Text("Not enough data").font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        Text("\(s.score)").font(.system(size: 30, weight: .bold, design: .rounded)).contentTransition(.numericText())
                        Text("/ 100").font(.caption).foregroundStyle(.secondary)
                    }
                }
                if s.insufficient != true {
                    GeometryReader { g in
                        ZStack(alignment: .leading) {
                            Capsule().fill(LinearGradient(colors: Self.bandColors, startPoint: .leading, endPoint: .trailing)).opacity(0.35)
                            Capsule().fill(Self.bandColors[s.band]).frame(width: max(10, g.size.width * CGFloat(s.score) / 100))
                        }
                    }
                    .frame(height: 10)
                    Text(s.label).font(.footnote.weight(.semibold)).foregroundStyle(Self.bandColors[s.band])
                }
                if let h = s.headline, !h.isEmpty { Text(h).font(.footnote).foregroundStyle(.secondary) }
                if let flags = s.flags, !flags.isEmpty {
                    ForEach(flags, id: \.self) { f in
                        Label(f, systemImage: "flag.fill").font(.footnote).foregroundStyle(.red)
                    }
                }
                DisclosureGroup(isExpanded: $showFactors) {
                    FactorList(score: s)
                } label: {
                    Text("\(s.evaluated ?? s.factors.count) of \(s.total ?? s.factors.count) factors · \(s.confidence ?? "") confidence")
                        .font(.caption).foregroundStyle(.secondary)
                }
                .tint(.secondary)
                Button {
                    model.rescore(with: model.newsQuery)
                } label: { Label("Re-score", systemImage: "arrow.clockwise") }
                    .buttonStyle(.glass).controlSize(.small)
            }
            .padding(14)
            .background(.fill.tertiary, in: .rect(cornerRadius: 20))
            .onAppear { showFactors = s.score >= 40 }
        }
    }
}

struct FactorList: View {
    var score: Score
    var body: some View {
        let known = score.factors.filter { $0.kind != "unknown" }.sorted { abs($0.points) != abs($1.points) ? abs($0.points) > abs($1.points) : $0.label < $1.label }
        let unknown = score.factors.filter { $0.kind == "unknown" }
        VStack(alignment: .leading, spacing: 8) {
            ForEach(known) { f in
                HStack(alignment: .top, spacing: 10) {
                    Text(f.points > 0 ? "+\(f.points)" : "\(f.points)")
                        .font(.caption.weight(.bold).monospacedDigit())
                        .frame(width: 36, alignment: .trailing)
                        .foregroundStyle(f.kind == "risk" ? Color.red : f.kind == "good" ? Color.green : Color.secondary)
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 6) {
                            Text(f.label).font(.footnote.weight(.semibold))
                            if f.direct != nil { Image(systemName: "flag.fill").font(.caption2).foregroundStyle(.red) }
                        }
                        Text(f.evidence).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if !unknown.isEmpty {
                DisclosureGroup("No data for \(unknown.count) factor\(unknown.count == 1 ? "" : "s")") {
                    ForEach(unknown) { f in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(f.label).font(.caption.weight(.semibold))
                            Text(f.evidence).font(.caption2).foregroundStyle(.secondary)
                        }.padding(.vertical, 2)
                    }
                }
                .font(.caption).tint(.secondary)
            }
        }
        .padding(.top, 6)
    }
}

// MARK: - News

struct NewsSection: View {
    @Environment(AppModel.self) private var model
    var record: ParcelRecord

    var body: some View {
        @Bindable var model = model
        if model.score != nil || model.news != nil {
            SectionBox(title: "News") {
                VStack(alignment: .leading, spacing: 10) {
                    if let n = model.news {
                        if let cands = n.candidates, !cands.isEmpty {
                            ScrollView(.horizontal, showsIndicators: false) {
                                HStack(spacing: 6) {
                                    ForEach(cands) { c in
                                        Button { model.newsQuery = c.query; model.searchNews(c.query) } label: {
                                            Text(c.phrase ?? c.query).font(.caption).lineLimit(1)
                                        }
                                        .buttonStyle(.glass).controlSize(.small)
                                        .tint(n.query == c.query ? .orange : nil)
                                    }
                                }
                            }.scrollClipDisabled()
                        }
                        HStack(spacing: 8) {
                            TextField("Search the news for…", text: $model.newsQuery)
                                .textFieldStyle(.roundedBorder)
                                .submitLabel(.search)
                                .onSubmit { model.searchNews(model.newsQuery) }
                            if model.newsBusy { ProgressView().controlSize(.small) }
                        }
                        if let q = n.query, !q.isEmpty {
                            HStack {
                                Text("Searched: \(q)").font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                                Spacer()
                                Button("Score with this search") { model.rescore(with: q) }.font(.caption2)
                            }
                        }
                        if let arts = n.articles, !arts.isEmpty {
                            ForEach(arts.prefix(12)) { a in ArticleRow(article: a) }
                        } else {
                            Text(n.note ?? (n.query.map { "No news found for \($0)." } ?? "Nothing to search the news for."))
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        if let errs = n.errors, !errs.isEmpty {
                            Text(errs.joined(separator: " · ")).font(.caption2).foregroundStyle(.tertiary)
                        }
                    } else {
                        Text("News arrives with the score.").font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
    }
}

struct ArticleRow: View {
    var article: Article
    private var toneColor: Color? {
        switch article.tone { case "distress": .red; case "revival": .green; case "mixed": .orange; default: nil }
    }
    private var toneLabel: String? {
        switch article.tone { case "distress": "distress"; case "revival": "renewal"; case "mixed": "mixed"; default: nil }
    }
    var body: some View {
        if let u = URL(string: article.url) {
            Link(destination: u) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(article.title).font(.footnote.weight(.semibold)).foregroundStyle(.primary).multilineTextAlignment(.leading)
                    HStack(spacing: 6) {
                        if let t = toneLabel, let c = toneColor {
                            Text(t).font(.caption2.weight(.semibold)).padding(.horizontal, 6).padding(.vertical, 2).background(c.opacity(0.18), in: .capsule).foregroundStyle(c)
                        }
                        Text([article.source, article.date].compactMap { $0 }.joined(separator: " · ")).font(.caption2).foregroundStyle(.secondary)
                    }
                    if let s = article.snippet, !s.isEmpty { Text(s).font(.caption).foregroundStyle(.secondary).lineLimit(2) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            Divider()
        }
    }
}

// MARK: - Auditor pages and raw fields

struct DetailsSections: View {
    var details: Details
    var body: some View {
        let shown = details.sections.filter { !$0.tables.isEmpty || $0.error != nil }
        ForEach(Array(shown.enumerated()), id: \.element.id) { i, s in
            SectionBox(title: s.title, url: s.url.flatMap(URL.init), expanded: i < 2) {
                if let e = s.error {
                    Text("Couldn't load this page: \(e)").font(.caption).foregroundStyle(.secondary)
                } else {
                    VStack(alignment: .leading, spacing: 12) {
                        ForEach(Array(s.tables.enumerated()), id: \.offset) { _, t in
                            if let title = t.title, !title.isEmpty { Text(title).font(.caption.weight(.semibold)) }
                            TableView(headers: t.header == true ? t.rows.first ?? [] : [], rows: t.header == true ? Array(t.rows.dropFirst()) : t.rows)
                        }
                    }
                }
            }
        }
    }
}

struct AllFields: View {
    var record: ParcelRecord
    @State private var showEmpty = false
    var body: some View {
        let fields = record.allFields
        SectionBox(title: "All fields (\(fields.count))", expanded: false) {
            VStack(alignment: .leading, spacing: 0) {
                Toggle("Show empty values", isOn: $showEmpty).font(.caption).padding(.bottom, 6)
                ForEach(fields.filter { showEmpty || !$0.value.isEmpty }, id: \.raw) { f in
                    HStack(alignment: .top, spacing: 10) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(f.label).font(.caption.weight(.semibold))
                            if f.label != f.raw { Text(f.raw).font(.caption2).foregroundStyle(.tertiary) }
                        }
                        .frame(width: 140, alignment: .leading)
                        Text(f.value).font(.caption).textSelection(.enabled)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 5)
                    Divider()
                }
            }
        }
    }
}

/// A key/value or grid table, scrolling sideways when wide.
struct TableView: View {
    var headers: [String]
    var rows: [[String]]
    var body: some View {
        let keyValue = headers.isEmpty && !rows.isEmpty && rows.allSatisfy { $0.count == 2 }
        if keyValue {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(rows.enumerated()), id: \.offset) { _, r in
                    HStack(alignment: .top, spacing: 10) {
                        Text(r[0]).font(.caption.weight(.semibold)).foregroundStyle(.secondary).frame(width: 140, alignment: .leading)
                        Text(r[1]).font(.caption).textSelection(.enabled)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 5)
                    Divider()
                }
            }
        } else {
            ScrollView(.horizontal, showsIndicators: false) {
                Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 6) {
                    if !headers.isEmpty {
                        GridRow { ForEach(Array(headers.enumerated()), id: \.offset) { _, h in Text(h).font(.caption.weight(.semibold)).foregroundStyle(.secondary) } }
                        Divider()
                    }
                    ForEach(Array(rows.prefix(60).enumerated()), id: \.offset) { _, r in
                        GridRow { ForEach(Array(r.enumerated()), id: \.offset) { _, c in Text(c).font(.caption).lineLimit(3) } }
                    }
                }
            }
            if rows.count > 60 { Text("Showing 60 of \(rows.count) rows").font(.caption2).foregroundStyle(.tertiary) }
        }
    }
}

// MARK: - Section chrome

struct SectionTitle: View {
    var text: String
    init(_ text: String) { self.text = text }
    var body: some View { Text(text).font(.caption.weight(.semibold)).textCase(.uppercase).foregroundStyle(.secondary) }
}

struct SectionBox<Content: View>: View {
    var title: String
    var url: URL? = nil
    var expanded = true
    @ViewBuilder var content: () -> Content
    @State private var isExpanded: Bool?

    var body: some View {
        DisclosureGroup(isExpanded: Binding(get: { isExpanded ?? expanded }, set: { isExpanded = $0 })) {
            content().padding(.top, 8)
        } label: {
            HStack(spacing: 6) {
                Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(.primary)
                if let url { Link(destination: url) { Image(systemName: "arrow.up.right").font(.caption) } }
            }
        }
        .tint(.secondary)
        .padding(14)
        .background(.fill.tertiary, in: .rect(cornerRadius: 20))
    }
}


// MARK: - Police & fire calls

struct CallsSection: View {
    @Environment(AppModel.self) private var model
    var record: ParcelRecord

    private static let iso: DateFormatter = {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = .gmt
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"; return f
    }()

    var body: some View {
        @Bindable var model = model
        SectionBox(title: "Police & fire calls") {
            VStack(alignment: .leading, spacing: 10) {
                if let c = model.calls {
                    Picker("Window", selection: $model.callsSpan) {
                        ForEach(CallsSpan.allCases) { s in
                            Text(c.windows[s.rawValue].map { "\(s.title) \($0.total)" } ?? s.title).tag(s)
                        }
                    }
                    .pickerStyle(.segmented)
                    if !c.coverage {
                        Text(c.note ?? "No public police or fire call feed covers this address yet.")
                            .font(.caption).foregroundStyle(.secondary)
                    } else {
                        let cutoff = Self.iso.string(from: Date().addingTimeInterval(-Double(model.callsSpan.days) * 86400))
                        let sel = c.calls.filter { $0.time >= cutoff }
                        let police = sel.filter { $0.agency == "police" }.count
                        let on = sel.filter(\.onParcel).count
                        if sel.isEmpty {
                            Text("No calls within \(Int(c.radius ?? 45)) m in the last \(model.callsSpan.title.lowercased()).")
                                .font(.footnote).foregroundStyle(.secondary)
                        } else {
                            Text("\(sel.count) call\(sel.count == 1 ? "" : "s") within \(Int(c.radius ?? 45)) m: \(police) police, \(sel.count - police) fire/EMS" + (on > 0 ? "; \(on) on this parcel" : "; none on the parcel itself"))
                                .font(.footnote).foregroundStyle(.secondary)
                            ForEach(sel.prefix(60)) { call in CallRow(call: call) }
                            if sel.count > 60 { Text("Showing the latest 60 of \(sel.count).").font(.caption2).foregroundStyle(.tertiary) }
                        }
                        if let note = c.note {
                            Text(note).font(.caption2).foregroundStyle(.tertiary).padding(.top, 4)
                        }
                        let srcs = c.sources.map { $0.name + ($0.latest.map { " (latest \($0.prefix(10)))" } ?? "") }
                        if !srcs.isEmpty { Text("Sources: " + srcs.joined(separator: " · ")).font(.caption2).foregroundStyle(.tertiary) }
                    }
                } else if let e = model.callsError {
                    Text("Couldn't load the dispatch feeds: \(e)").font(.caption).foregroundStyle(.secondary)
                } else {
                    HStack(spacing: 8) { ProgressView().controlSize(.small); Text("Checking the public dispatch feeds…").font(.caption).foregroundStyle(.secondary) }
                }
            }
        }
    }
}

struct CallRow: View {
    var call: ServiceCall
    private var categoryLabel: String? {
        switch call.category {
        case "fire": "fire"; case "alarm": "alarm"; case "medical": "medical"; case "property": "property crime"
        case "disorder": "disorder"; case "traffic": "traffic"; case "admin": "admin"; default: nil
        }
    }
    private var typeColor: Color {
        switch call.category { case "fire": .red; case "property": .orange; default: .primary }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 6) {
                Text(call.time.replacingOccurrences(of: "T", with: " ").prefix(16)).font(.caption2.monospacedDigit()).foregroundStyle(.secondary)
                Text(call.agency == "fire" ? "FIRE/EMS" : "POLICE").font(.caption2.weight(.bold))
                    .padding(.horizontal, 6).padding(.vertical, 1)
                    .background((call.agency == "fire" ? Color.red : Color.blue).opacity(0.16), in: .capsule)
                    .foregroundStyle(call.agency == "fire" ? Color.red : Color.blue)
                if let l = categoryLabel { Text(l).font(.caption2).foregroundStyle(.secondary) }
                if call.onParcel {
                    Text("on this parcel").font(.caption2.weight(.semibold)).padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Color.orange.opacity(0.2), in: .capsule).foregroundStyle(.orange)
                } else {
                    Text("\(call.distance) m").font(.caption2).foregroundStyle(.tertiary)
                }
            }
            Text(call.type).font(.footnote.weight(.semibold)).foregroundStyle(typeColor)
            + Text(call.disposition.map { " · \($0)" } ?? "").font(.footnote).foregroundStyle(.secondary)
            + Text(call.extra.map { " · \($0)" } ?? "").font(.footnote).foregroundStyle(.secondary)
            if let a = call.address { Text(a).font(.caption2).foregroundStyle(.tertiary) }
            Divider().padding(.top, 4)
        }
    }
}
