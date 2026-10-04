import Foundation

/// Editable projection of the Web client's `auto_meta` contract.
/// The backend remains the source of truth and validates the final payload.
struct ChatAutoScheduleDraft: Sendable, Equatable {
    var frequency: String
    var time: String
    var weekday: String
    var interval: String
    var cron: String
    var timezone: String

    init(
        frequency: String = "daily",
        time: String = "09:30",
        weekday: String = "1",
        interval: String = "30m",
        cron: String = "30 9 * * *",
        timezone: String = "Asia/Shanghai"
    ) {
        self.frequency = frequency
        self.time = time
        self.weekday = weekday
        self.interval = interval
        self.cron = cron
        self.timezone = timezone
    }

    init?(template: ChatTemplateItem) {
        let schedule = template.schedule
        let config = template.cardConfig
        let planType = Self.string(in: [schedule, config], keys: ["plan_type", "planType"])
        let explicitType = Self.string(in: [schedule, config], keys: ["schedule_type", "scheduleType"])
            .lowercased()
        let rawFrequency = Self.string(in: [schedule, config], keys: ["freq", "frequency"])
            .lowercased()
        guard planType != "manual", explicitType != "none", rawFrequency != "manual" else { return nil }
        let scheduleKeys = [
            "planType", "plan_type", "freq", "frequency", "time", "scheduleHint", "schedule_hint",
            "intervalMinutes", "interval_minutes", "weekday", "week_day", "weekdays", "cron", "cronExpr",
            "schedule_type", "scheduleType", "schedule_value", "scheduleValue",
        ]
        guard scheduleKeys.contains(where: { key in
            [schedule, config].contains { source in
                guard let value = source[key]?.stringValue else { return false }
                return !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            }
        }) else { return nil }

        let hintedTime = Self.normalizedTime(
            Self.string(in: [schedule, config], keys: ["time"]),
            fallback: "09:30"
        )
        let explicitValue = Self.string(in: [schedule, config], keys: ["schedule_value", "scheduleValue"])
        let parsedWeekly = explicitType == "cron" ? Self.weeklyParts(explicitValue) : nil
        let inferredFrequency: String
        if parsedWeekly != nil {
            inferredFrequency = "weekly"
        } else if ["daily", "interval", "cron"].contains(explicitType) {
            inferredFrequency = explicitType == "cron" ? "custom" : explicitType
        } else if rawFrequency == "weekly" || rawFrequency == "week" {
            inferredFrequency = "weekly"
        } else if rawFrequency == "cron" || rawFrequency == "custom" {
            inferredFrequency = "custom"
        } else if rawFrequency == "interval" || rawFrequency.range(of: #"^\d+\s*[mh]$"#, options: .regularExpression) != nil {
            inferredFrequency = "interval"
        } else {
            inferredFrequency = "daily"
        }

        frequency = inferredFrequency
        time = parsedWeekly?.time
            ?? (explicitType == "daily" ? Self.normalizedTime(explicitValue, fallback: hintedTime) : hintedTime)
        weekday = parsedWeekly?.weekday
            ?? Self.validWeekday(Self.string(in: [schedule, config], keys: ["weekday", "week_day"]))
        interval = Self.normalizedInterval(
            explicitType == "interval" ? explicitValue : rawFrequency,
            fallback: Self.string(in: [schedule, config], keys: ["interval_minutes", "intervalMinutes"])
        )
        cron = explicitType == "cron" && !explicitValue.isEmpty
            ? explicitValue
            : Self.string(in: [schedule, config], keys: ["cron", "cronExpr"])
        if cron.isEmpty { cron = Self.dailyCron(time: time) }
        timezone = Self.string(in: [schedule, config], keys: ["timezone"])
        if timezone.isEmpty { timezone = "Asia/Shanghai" }
    }

    var isValid: Bool {
        guard !timezone.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        switch frequency {
        case "daily", "weekly": return Self.isValidTime(time)
        case "interval": return interval.range(of: #"^[1-9]\d*[smhd]$"#, options: .regularExpression) != nil
        case "custom": return cron.split(whereSeparator: \.isWhitespace).count == 5
        default: return false
        }
    }

    var summary: String {
        switch frequency {
        case "weekly": return "每周" + Self.weekdayName(weekday) + " " + Self.normalizedTime(time)
        case "interval": return "每 " + Self.normalizedInterval(interval)
        case "custom": return "cron " + cron
        default: return "每天 " + Self.normalizedTime(time)
        }
    }

    func autoMeta(for template: ChatTemplateItem) -> [String: JSONValue] {
        let scheduleType: String
        let scheduleValue: String
        switch frequency {
        case "weekly":
            scheduleType = "cron"
            scheduleValue = Self.weeklyCron(time: time, weekday: weekday)
        case "interval":
            scheduleType = "interval"
            scheduleValue = Self.normalizedInterval(interval)
        case "custom":
            scheduleType = "cron"
            scheduleValue = cron.trimmingCharacters(in: .whitespacesAndNewlines)
        default:
            scheduleType = "daily"
            scheduleValue = Self.normalizedTime(time)
        }

        var result: [String: JSONValue] = [
            "task_type": .string(template.taskType),
            "schedule_type": .string(scheduleType),
            "schedule_value": .string(scheduleValue),
            "timezone": .string(timezone.trimmingCharacters(in: .whitespacesAndNewlines)),
            "source": .string("auto"),
            "plan_type": .string("repeat"),
            "template_id": .string(template.key),
        ]

        var params = template.variableDefaults
        if let configured = template.cardConfig["params"]?.objectValue { params.merge(configured) { _, new in new } }
        if let scheduled = template.schedule["params"]?.objectValue { params.merge(scheduled) { _, new in new } }
        if !params.isEmpty { result["params"] = .object(params) }

        let semanticKeys = [
            "plugin", "parameter_schema", "conditions", "universe", "sort", "labels",
            "required_dimensions", "optional_dimensions", "metrics", "output_contract",
            "data_plan", "evaluation", "execution_profile", "completion_policy",
            "lifecycle_schema_version",
        ]
        for key in semanticKeys {
            if let value = template.schedule[key] ?? template.cardConfig[key], !value.isEmptyContainer {
                result[key] = value
            }
        }
        return result
    }

    static func isAutoCommand(_ value: String) -> Bool {
        value.trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .hasPrefix("@auto")
    }

    private static func string(in sources: [[String: JSONValue]], keys: [String]) -> String {
        for source in sources {
            for key in keys {
                if let value = source[key]?.stringValue?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty {
                    return value
                }
            }
        }
        return ""
    }

    private static func normalizedTime(_ value: String, fallback: String = "09:30") -> String {
        let parts = value.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: ":")
        guard parts.count == 2,
              let hour = Int(parts[0]), (0...23).contains(hour),
              let minute = Int(parts[1]), (0...59).contains(minute) else { return fallback }
        return String(format: "%02d:%02d", hour, minute)
    }

    private static func isValidTime(_ value: String) -> Bool {
        normalizedTime(value, fallback: "") != ""
    }

    private static func normalizedInterval(_ value: String, fallback: String = "30m") -> String {
        let candidate = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if candidate.range(of: #"^[1-9]\d*[smhd]$"#, options: .regularExpression) != nil { return candidate }
        if let minutes = Int(candidate), minutes > 0 { return "\(minutes)m" }
        let fallback = fallback.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if fallback.range(of: #"^[1-9]\d*[smhd]$"#, options: .regularExpression) != nil { return fallback }
        if let minutes = Int(fallback), minutes > 0 { return "\(minutes)m" }
        return "30m"
    }

    private static func validWeekday(_ value: String) -> String {
        (0...6).contains(Int(value) ?? -1) ? value : "1"
    }

    private static func dailyCron(time: String) -> String {
        let parts = normalizedTime(time).split(separator: ":")
        return "\(Int(parts[1]) ?? 30) \(Int(parts[0]) ?? 9) * * *"
    }

    private static func weeklyCron(time: String, weekday: String) -> String {
        "\(dailyCron(time: time).dropLast())\(validWeekday(weekday))"
    }

    private static func weeklyParts(_ value: String) -> (time: String, weekday: String)? {
        let parts = value.split(whereSeparator: \.isWhitespace).map(String.init)
        guard parts.count == 5,
              parts[2] == "*", parts[3] == "*",
              let minute = Int(parts[0]), (0...59).contains(minute),
              let hour = Int(parts[1]), (0...23).contains(hour),
              (0...6).contains(Int(parts[4]) ?? -1) else { return nil }
        return (String(format: "%02d:%02d", hour, minute), parts[4])
    }

    private static func weekdayName(_ value: String) -> String {
        ["日", "一", "二", "三", "四", "五", "六"][Int(validWeekday(value)) ?? 1]
    }
}
