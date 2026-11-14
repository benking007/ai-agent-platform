"""Public prose keeps investment boundaries, not platform incident reports."""
from __future__ import annotations

import unittest

from app.mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE, UNVERIFIED_ANALYSIS_NOTICE, sanitize_public_response


class PublicResponseTests(unittest.TestCase):
    def test_conclusion_boundary_is_replaced_not_erased(self):
        text = "本次尚未完成全部必要核验，暂不能给出完整结论。\n\n现金流仍承压。"
        shown = sanitize_public_response(text)
        self.assertIn(UNVERIFIED_ANALYSIS_NOTICE, shown.text)
        self.assertIn("现金流仍承压", shown.text)
        self.assertIn("research_partial", shown.issue_categories)
        self.assertNotIn("核验", shown.text)
        self.assertEqual(sanitize_public_response(shown.text).text, shown.text)

    def test_legacy_work_turn_fallback_does_not_offer_nonexistent_confirmation(self):
        for material in ("已取得的 10 份来源资料和未完成事项已保留。",
                         "未完成事项已保留，当前没有足够的已核验材料。"):
            with self.subTest(material=material):
                text = ("本次尚未完成全部必要核验，暂不能给出完整结论。\n\n" + material
                        + "请补充所需信息或继续发起核验；不要将当前阶段性结果视为完整的投资依据。")
                shown = sanitize_public_response(text)
                self.assertEqual(shown.text, NEUTRAL_UNAVAILABLE_RESPONSE)
                self.assertIn("research_partial", shown.issue_categories)
                self.assertNotIn("补充", shown.text)
                self.assertNotIn("保留", shown.text)

    def test_legacy_fallback_examples_in_code_remain_opaque(self):
        text = ("```text\n本次尚未完成全部必要核验，暂不能给出完整结论。\n"
                "请补充所需信息或继续发起核验；不要将当前阶段性结果视为完整的投资依据。\n```")
        self.assertEqual(sanitize_public_response(text).text, text)

    def test_previously_humanized_run757_fallback_is_not_republished_as_confirmation(self):
        text = ("已取得的 10 份来源资料和未完成事项已保留。要继续，可以补上所需信息，或直接发起核验。"
                "目前的阶段性结果还不足以为完整的投资依据。")
        self.assertEqual(sanitize_public_response(text).text, NEUTRAL_UNAVAILABLE_RESPONSE)

    def test_old_prefix_removed_without_changing_actual_claims(self):
        text = "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n## 结论\n收入增长5%，现金流仍承压。"
        result = sanitize_public_response(text)
        self.assertEqual(result.text, "## 结论\n收入增长5%，现金流仍承压。")
        self.assertIn("research_partial", result.issue_categories)

    def test_bold_old_prefix_removed_with_safe_markdown(self):
        for wrapper in ["**", "__"]:
            text = wrapper + "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。" + wrapper + "\n\n## 结论\n保持观望。"
            with self.subTest(wrapper=wrapper):
                self.assertEqual(sanitize_public_response(text).text, "## 结论\n保持观望。")

    def test_legacy_deterministic_template_never_becomes_verified_report(self):
        text = "## 本次请求目标\n- 分析600570\n\n## 执行情况\n- 工具调用：44次。\n\n## 未能回答的原因\n- 数据源或模型上游调用失败，未获得稳定响应。\n\n## 已确认的有限结论\n- web_fetch：未经核验的原始摘录"
        result = sanitize_public_response(text)
        self.assertEqual(result.text, NEUTRAL_UNAVAILABLE_RESPONSE)
        self.assertIn("internal_diagnostics", result.issue_categories)
        self.assertIn("tool_failure", result.issue_categories)

    def test_operational_section_removed_with_nested_headings(self):
        text = "## 结论\n先观察，不追涨。\n\n## 未能回答的原因\n### 工具\n数据接口异常。\n\n## 风险\n现金流承压。"
        result = sanitize_public_response(text)
        self.assertEqual(result.text, "## 结论\n先观察，不追涨。\n\n## 风险\n现金流承压。")
        self.assertIn("tool_failure", result.issue_categories)

    def test_mixed_sentence_keeps_financial_claim(self):
        result = sanitize_public_response("股价低于20日均线。工具调用超时，相关结果未能返回。不要追涨。")
        self.assertEqual(result.text, "股价低于20日均线。不要追涨。")
        self.assertIn("platform_timeout", result.issue_categories)

    def test_mixed_financial_sentence_does_not_whitelist_platform_failure(self):
        result = sanitize_public_response("公司营收增长5%。接口异常，请稍后重试。现金流承压。")
        self.assertEqual(result.text, "公司营收增长5%。现金流承压。")
        self.assertIn("tool_failure", result.issue_categories)
        self.assertEqual(
            sanitize_public_response("接口异常，无法读取公司财报。保持观望。").text,
            "保持观望。",
        )

    def test_persistence_boilerplate_removed_not_useful_answer(self):
        for prefix in [
            "资料页没有保存成功，下面是完整回答。",
            "研究版本记录本次未保存成功；以下回复不代表研究状态已更新。",
            "【历史阶段性结果：研究未完成，仍有证据或核验缺口；不可视为完整结论。】",
            "本轮未明确关联既有研究前版；以下回复不代表原研究版本已更新。",
        ]:
            with self.subTest(prefix=prefix):
                self.assertEqual(sanitize_public_response(prefix + "\n\n保持观望。").text, "保持观望。")
                self.assertEqual(sanitize_public_response(prefix + "保持观望。").text, "保持观望。")

    def test_platform_subject_not_exempted_by_company_keyword(self):
        diagnostics = [
            "本次分析存在数据缺口，无法判断公司基本面。",
            "由于数据源接口异常，公司现金流分析不完整。",
            "我未能获取公司的财报。",
            "抓取公司公告失败，分析不完整。",
            "平台分析存在数据不足，无法判断利润趋势。",
        ]
        for diagnostic in diagnostics:
            with self.subTest(diagnostic=diagnostic):
                result = sanitize_public_response("公司营收增长5%。" + diagnostic + "若回款放缓，现金流将承压。")
                self.assertEqual(result.text, "公司营收增长5%。若回款放缓，现金流将承压。")
                self.assertTrue(result.issue_categories)

    def test_historical_readout_failure_removed_but_available_actions_remain(self):
        action = "你可以直接看上面的研报，或接着问结论和风险。"
        for agent in ["专家", "麦复AI专家", "选股专家"]:
            with self.subTest(agent=agent):
                shown = sanitize_public_response(f"{agent}的材料到了，但我没写成解读。" + action)
                self.assertEqual(shown.text, action)
                self.assertIn("internal_diagnostics", shown.issue_categories)
        self.assertFalse(sanitize_public_response("可以查看上方结果，或继续提问。").issue_categories)

    def test_financial_shortfalls_and_disclosure_truth_remain_unchanged(self):
        for text in [
            "现金流存在缺口，可能需要再融资。",
            "公司尚未披露第四季度利润，估值仅按已披露中报测算。",
            "应收账款周转天数没有披露，不能据此认定回款改善。",
            "如果收入增长不及预期，估值假设失效。",
            "公司客户的API接口异常导致产品销售承压。",
            "The issuer has not disclosed annual earnings; valuation uses interim earnings only.",
        ]:
            with self.subTest(text=text):
                result = sanitize_public_response(text)
                self.assertEqual(result.text, text)
                self.assertFalse(result.changed)
                self.assertEqual(result.issue_categories, ())

    def test_gap_heading_preserves_issuer_risk_not_platform_details(self):
        text = "## 数据缺口\n公司尚未披露最新现金流，估值假设为现金流不再恶化。\n数据接口返回HTTP 404。\n\n## 操作\n等待回踩。"
        result = sanitize_public_response(text)
        self.assertIn("## 需关注的事项", result.text)
        self.assertIn("公司尚未披露最新现金流", result.text)
        self.assertNotIn("HTTP", result.text)
        self.assertIn("## 操作", result.text)

    def test_gap_section_with_only_diagnostics_does_not_leave_empty_heading(self):
        result = sanitize_public_response("## 数据缺口\n当前研究未完成，缺数据。")
        self.assertEqual(result.text, NEUTRAL_UNAVAILABLE_RESPONSE)

    def test_no_answer_does_not_claim_success(self):
        for text in [
            "LLMError: MyBot 输入预算已满；未向模型发送截断的工具协议。",
            "数据源或模型上游调用失败，未获得稳定响应。",
            "当前研究尚未完成完整分析。",
            "接口异常，请稍后重试。",
            "查询无数据：本次未取得数据。",
            "存在未解决的证据或核验缺口。",
            "数据缺失，分析不完整。",
            "Incomplete analysis due to missing data.",
        ]:
            with self.subTest(text=text):
                result = sanitize_public_response(text)
                self.assertEqual(result.text, NEUTRAL_UNAVAILABLE_RESPONSE)
                self.assertTrue(result.issue_categories)
                self.assertNotIn("完成", result.text)

    def test_fenced_and_indented_code_is_not_treated_as_instructions(self):
        text = "诊断示例：\n```text\n## 本次请求目标\n## 执行情况\n## 未能回答的原因\nLLMError: timeout\n```\n\n    接口异常\n\n以下是正常分析。"
        result = sanitize_public_response(text)
        self.assertEqual(result.text, text)
        self.assertEqual(result.issue_categories, ())

    def test_opaque_protocol_comment_and_code_survive_other_cleanup(self):
        marker = '<!--library_page {"id":1,"title":"接口异常",\n"summary":"缺数据"}-->'
        code = "```\n## 接口异常\n\n\n\n保持原样\n```"
        text = "接口异常，请稍后重试。\n\n" + marker + "\n\n" + code
        result = sanitize_public_response(text)
        self.assertEqual(result.text, marker + "\n\n" + code)

    def test_raw_traceback_not_left_as_fragmented_source(self):
        text = 'Traceback (most recent call last):\n  File "/app/model.py", line 4\nValueError: invalid protocol\n\n保持观望。'
        result = sanitize_public_response(text)
        self.assertEqual(result.text, "保持观望。")

    def test_markdown_links_and_formatting_are_preserved(self):
        text = "## 结论\n**持观望态度**，[公告](https://example.test/a?error=500)显示营收增长5.5%。\n\n| 项目 | 数值 |\n| --- | --- |\n| 净利润 | 10 |"
        self.assertEqual(sanitize_public_response(text).text, text)

    def test_empty_and_normal_responses_do_not_generate_failure(self):
        for text in ["", " \n", "正常结论。", None]:
            with self.subTest(text=text):
                result = sanitize_public_response(text)
                self.assertEqual(result.text, text or "")
                self.assertFalse(result.changed)
                self.assertFalse(result.issue_categories)

    def test_idempotent_including_neutral_output(self):
        for text in [
            "接口异常。", "## 数据缺口\n公司利润尚未披露。\n工具调用超时。",
            "本次研究仍存在未解决的证据或核验缺口，以下为有边界的阶段性结论。\n\n先观察。",
        ]:
            with self.subTest(text=text):
                first = sanitize_public_response(text)
                second = sanitize_public_response(first.text)
                self.assertEqual(second.text, first.text)
                self.assertFalse(second.changed)
                self.assertEqual(second.issue_categories, ())


if __name__ == "__main__":
    unittest.main()
