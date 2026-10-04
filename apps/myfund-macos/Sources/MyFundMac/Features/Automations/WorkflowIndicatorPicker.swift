import SwiftUI

/// Browse translated labels without remembering which category owns a field.
struct WorkflowIndicatorPicker: View {
    let fields: [WorkflowIndicatorField]
    let selectedPath: String
    let select: (String) -> Void
    @State private var query = ""
    @FocusState private var searchFocused: Bool

    private var matches: [WorkflowIndicatorField] { WorkflowIndicatorCatalog.matching(query, in: fields) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").foregroundStyle(MyFundPalette.tertiaryText)
                TextField("搜索名称、缩写或目标状态", text: $query)
                    .textFieldStyle(.plain).font(.system(size: 13))
                    .focused($searchFocused)
                    .onSubmit { if let first = matches.first { select(first.path) } }
                    .accessibilityLabel("搜索指标")
                if !query.isEmpty {
                    Button { query = ""; searchFocused = true } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.plain).foregroundStyle(MyFundPalette.tertiaryText)
                        .help("清除搜索").accessibilityLabel("清除指标搜索")
                }
            }
            .padding(10)
            .background(MyFundPalette.secondarySurface, in: RoundedRectangle(cornerRadius: 9))

            HStack {
                Text(query.isEmpty ? "当前产品可用指标" : "搜索结果")
                Spacer()
                Text("\(matches.count) 项").monospacedDigit()
            }
            .font(.caption).foregroundStyle(MyFundPalette.secondaryText)

            if matches.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "magnifyingglass").font(.title2.weight(.light))
                    Text("没有匹配的指标")
                    Text("试试“布林”“RSI”或“下轨”")
                        .font(.caption).foregroundStyle(MyFundPalette.tertiaryText)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 3) {
                            ForEach(WorkflowIndicatorCatalog.groups(in: matches), id: \.self) { group in
                                Text(WorkflowIndicatorCatalog.groupTitle(group))
                                    .font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.tertiaryText)
                                    .padding(.top, 9).padding(.horizontal, 10)
                                ForEach(matches.filter { $0.group == group }) { field in
                                    Button { select(field.path) } label: {
                                        HStack(spacing: 9) {
                                            VStack(alignment: .leading, spacing: 4) {
                                                Text(field.label).font(.system(size: 13, weight: .regular))
                                                Text([field.path, field.unit].filter { !$0.isEmpty }.joined(separator: " · "))
                                                    .font(.system(size: 11)).foregroundStyle(MyFundPalette.secondaryText)
                                            }
                                            Spacer(minLength: 4)
                                            if field.path == selectedPath {
                                                Image(systemName: "checkmark").font(.caption.weight(.medium)).foregroundStyle(MyFundPalette.systemBlue)
                                            }
                                        }
                                        .padding(10).frame(maxWidth: .infinity, alignment: .leading)
                                        .background(field.path == selectedPath ? MyFundPalette.systemBlue.opacity(0.07) : Color.clear, in: RoundedRectangle(cornerRadius: 8))
                                        .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain).id(field.path)
                                    .accessibilityLabel("选择指标：\(field.label)")
                                    .accessibilityAddTraits(field.path == selectedPath ? .isSelected : [])
                                }
                            }
                        }
                    }
                    .onAppear { proxy.scrollTo(selectedPath, anchor: .center) }
                    .onChange(of: query) { _, _ in if let first = matches.first { proxy.scrollTo(first.path, anchor: .top) } }
                }
            }
        }
        .padding(14).frame(width: 350, height: 440)
        .background(MyFundPalette.surface)
        .onAppear { searchFocused = true }
    }
}
