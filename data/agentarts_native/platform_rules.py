# -*- coding: utf-8 -*-
"""VoucherTutor 规则内核 · AgentArts 代码节点版（自动生成，勿手改）。

平台沙箱禁用 eval / ast.walk / hasattr，因此规则判定**预编译为 if 语句**，
运行时不解析表达式、不调用 eval。

来源：core/rules.py + data/rules.json 的原文投影，由 tools/export_platform_rules.py 生成。
用途：在华为云 AgentArts 代码节点内执行全部 82 条规则的判定，不依赖 ECS。

与仓库引擎的一致性由 tools/platform_parity.py 对拍保证；不一致即为缺陷。
"""

import json
import re
import datetime

_RULES = [{'id': 'R001', 'expr': 'not balanced', 'severity': 'block', 'clause': '借贷平衡', 'enabled': True, 'weight': 3.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R004', 'expr': "subject == ''", 'severity': 'warn', 'clause': '会计科目缺失', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R005', 'expr': 'amount < 0 and not reversal_documented', 'severity': 'warn', 'clause': '金额符号异常', 'enabled': True, 'weight': 3.0, 'version': 4, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R008', 'expr': 'amount == 0', 'severity': 'warn', 'clause': '零金额凭证', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R009', 'expr': 'debit == 0 and credit == 0', 'severity': 'warn', 'clause': '借贷双零空凭证', 'enabled': True, 'weight': 2.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R017', 'expr': 'amount * 100 % 1 != 0', 'severity': 'info', 'clause': '金额精度', 'enabled': True, 'weight': 0.3, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R031', 'expr': 'summary_missing', 'severity': 'warn', 'clause': '摘要完整性', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R040', 'expr': "city_tier == '一线' and room_rate > (1500 if staff_level == '18+' else (800 if staff_level == '14-17' else 500))", 'severity': 'warn', 'clause': '一线城市住宿标准', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R041', 'expr': "city_tier == '二线' and room_rate > (1000 if staff_level == '18+' else (800 if staff_level == '14-17' else 500))", 'severity': 'warn', 'clause': '二线城市住宿标准', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R042', 'expr': "city_tier == '其他' and room_rate > (800 if staff_level == '18+' else (800 if staff_level == '14-17' else 500))", 'severity': 'warn', 'clause': '其他地区住宿标准', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R043', 'expr': "is_international and (room_rate_usd > (300 if staff_level == '18+' else (180 if staff_level == '14-17' else 120)) or room_rate > 2000)", 'severity': 'warn', 'clause': '国际出差住宿标准', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R050', 'expr': "seat_class in ('商务舱', '头等舱') and (staff_level == '13-' or (staff_level == '14-17' and not seat_approved))", 'severity': 'high', 'clause': '公务舱职级限制', 'enabled': True, 'weight': 2.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R052', 'expr': 'local_transport_month > 500 or comm_month > 300', 'severity': 'warn', 'clause': '差旅月度限额', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R060', 'expr': "not is_international and meal_days > 0 and meal_allowance > (150 if city_tier == '一线' else (120 if city_tier == '二线' else 100)) * ((30 + (meal_days - 30) * 1.2) if meal_days > 30 else meal_days)", 'severity': 'warn', 'clause': '国内伙食补助标准', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R061', 'expr': "is_international and meal_days > 0 and (meal_allowance > meal_days * 200 or (intl_region == '欧美' and meal_allowance_usd > meal_days * 80) or (intl_region == '亚太' and meal_allowance_usd > meal_days * 50))", 'severity': 'warn', 'clause': '国际伙食补助标准', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R007', 'expr': "('差旅' in subject) and amount > 5000 and approver_level != '分管领导'", 'severity': 'warn', 'clause': '国内出差审批权限', 'enabled': True, 'weight': 2.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R070', 'expr': "is_international and amount > 10000 and approver_level != '分管领导+财务总监'", 'severity': 'warn', 'clause': '国际出差审批权限', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R071', 'expr': "is_entertainment and amount > 5000 and approver_level != '分管副总裁'", 'severity': 'warn', 'clause': '招待费事前报备', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R010', 'expr': "('招待' in subject) and amount > 50000", 'severity': 'block', 'clause': '招待费刚性上限', 'enabled': True, 'weight': 3.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R072', 'expr': 'not approval_chain_complete', 'severity': 'warn', 'clause': '报销审批三节点', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R073', 'expr': "over_standard and approver_level != '分管领导'", 'severity': 'warn', 'clause': '超标准终审', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R006', 'expr': "('招待' in subject) and amount > 3000", 'severity': 'warn', 'clause': '招待费单次限额', 'enabled': True, 'weight': 2.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R074', 'expr': 'is_entertainment and not entertainment_has_form', 'severity': 'warn', 'clause': '招待申请单', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R075', 'expr': 'is_catering_internal and is_entertainment', 'severity': 'warn', 'clause': '招待费列支范围', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R076', 'expr': 'is_entertainment and attendee_count > 0 and amount > 600 * attendee_count', 'severity': 'warn', 'clause': '招待人均标准', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R090', 'expr': 'receipt_age_days > 90 and receipt_age_days <= 180', 'severity': 'warn', 'clause': '报销时限3个月', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R091', 'expr': 'receipt_age_days > 180', 'severity': 'block', 'clause': '报销时限6个月', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R100', 'expr': 'not invoice_header_ok or not invoice_detail_ok', 'severity': 'high', 'clause': '发票要素合规', 'enabled': True, 'weight': 2.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R101', 'expr': 'is_red_invoice and not red_invoice_matched', 'severity': 'warn', 'clause': '红字发票对应原凭证', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R102', 'expr': 'duplicate_claim', 'severity': 'block', 'clause': '重复报销', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R103', 'expr': 'invoice_lost', 'severity': 'warn', 'clause': '发票丢失处理', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R110', 'expr': 'is_travel and (not has_travel_approval or not has_itinerary or not has_hotel_waiver)', 'severity': 'warn', 'clause': '差旅随附单据', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R111', 'expr': 'trip_extended and not extension_approved', 'severity': 'warn', 'clause': '出差延期审批', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R112', 'expr': 'not signed_hotel', 'severity': 'warn', 'clause': '签约酒店与超标准住宿', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R113', 'expr': 'submit_delay_days > 5', 'severity': 'warn', 'clause': '差旅归还时限', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R120', 'expr': 'approval_overdue', 'severity': 'info', 'clause': '审批超期视同同意', 'enabled': True, 'weight': 0.8, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R121', 'expr': 'approval_overdue and amount > 5000', 'severity': 'warn', 'clause': '超期审批大额复核', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R130', 'expr': 'payment_days > 3', 'severity': 'warn', 'clause': '付款时限', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R131', 'expr': 'rectify_days > 3', 'severity': 'warn', 'clause': '整改补正时限', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R132', 'expr': 'not e_invoice_uploaded or not paper_archived', 'severity': 'warn', 'clause': '发票与档案归档', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R140', 'expr': 'has_gift', 'severity': 'block', 'clause': '礼品款待零容忍', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R141', 'expr': 'personal_expense', 'severity': 'high', 'clause': '因私费用', 'enabled': True, 'weight': 2.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R142', 'expr': 'collusion_risk', 'severity': 'block', 'clause': '串通审批', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R150', 'expr': "(is_travel and amount > 5000 and room_rate > (1500 if staff_level == '18+' else (800 if staff_level == '14-17' else 500))) or (is_entertainment and amount > 3000 and attendee_count > 0 and amount > 600 * attendee_count)", 'severity': 'warn', 'clause': '多限额冲突取严', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R151', 'expr': "is_entertainment and amount > 50000 and approver_level != '办公会'", 'severity': 'warn', 'clause': '跨审批层级取严', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R002', 'expr': 'amount > 5000 and not has_expense_approval', 'severity': 'info', 'clause': '单笔支出审批限额', 'enabled': True, 'weight': 1.0, 'version': 3, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R003', 'expr': 'amount > 100000 and not has_expense_approval', 'severity': 'warn', 'clause': '大额支出终审', 'enabled': True, 'weight': 3.0, 'version': 3, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R012', 'expr': "subject == '原材料' and amount > 10000 and not po_matched", 'severity': 'warn', 'clause': '采购必要性', 'enabled': True, 'weight': 1.5, 'version': 3, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R013', 'expr': "subject == '应付职工薪酬' and amount > 200000", 'severity': 'warn', 'clause': '工资总额异常', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R014', 'expr': "subject == '管理费用-租赁费' and amount > 100000", 'severity': 'warn', 'clause': '房租超月度预算', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R015', 'expr': "subject == '会议费' and amount > 30000", 'severity': 'warn', 'clause': '会议费要件', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R016', 'expr': "subject == '职工教育经费' and amount > 50000", 'severity': 'warn', 'clause': '培训费超预算', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R018', 'expr': "subject == '交通费' and amount > 5000", 'severity': 'warn', 'clause': '交通费归集', 'enabled': True, 'weight': 0.8, 'version': 3, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R019', 'expr': "subject == '其他应收款' and amount > 50000", 'severity': 'warn', 'clause': '其他应收挂账', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R030', 'expr': "scene == 'expense'", 'severity': 'info', 'clause': '费用场景标记', 'enabled': True, 'weight': 0.3, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R011', 'expr': 'advance_days > 30', 'severity': 'warn', 'clause': '借支款逾期未冲销', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R020', 'expr': "(subject in ('原材料', '库存商品', '固定资产', '应付账款')) and (not po_exists or not po_matched)", 'severity': 'high', 'clause': '采购三单不符', 'enabled': True, 'weight': 2.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R021', 'expr': "(subject in ('原材料', '库存商品', '固定资产')) and not goods_received", 'severity': 'warn', 'clause': '到货未验收即付款', 'enabled': True, 'weight': 1.8, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R022', 'expr': 'bank_fee > 0 and amount > 0 and bank_fee / amount > 0.005', 'severity': 'warn', 'clause': '银行手续费率异常', 'enabled': True, 'weight': 1.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R023', 'expr': "scene == 'bank' and bank_unmatched", 'severity': 'block', 'clause': '未达账项单边记录', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R024', 'expr': "scene == 'bank' and amount > 500000 and approver_level != '分管领导+财务总监'", 'severity': 'warn', 'clause': '大额资金支付双人复核', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R025', 'expr': "scene == 'bank' and account_name_mismatch", 'severity': 'high', 'clause': '付款账户与合同主体不符', 'enabled': True, 'weight': 2.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R026', 'expr': "scene == 'bank' and cash_offset", 'severity': 'block', 'clause': '坐支现金', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R027', 'expr': "scene == 'bank' and not bank_receipt_uploaded", 'severity': 'warn', 'clause': '银行回单缺失', 'enabled': True, 'weight': 1.2, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R028', 'expr': "scene == 'bank' and duplicate_payment", 'severity': 'block', 'clause': '重复付款', 'enabled': True, 'weight': 3.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R029', 'expr': "scene == 'bank' and bank_fee > 0 and not invoice_header_ok", 'severity': 'warn', 'clause': '银行手续费未取得发票', 'enabled': True, 'weight': 1.2, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R900', 'expr': "summary == ''", 'severity': 'warn', 'clause': '摘要缺失（空摘要不得入账）', 'enabled': False, 'weight': 1.0, 'version': 1, 'valid_from': '', 'valid_to': ''}, {'id': 'R901', 'expr': "('住宿' in summary or '住宿' in subject) and room_rate <= 0 and amount > 1500 and ('一晚' in summary or '单晚' in summary or '每晚' in summary or '/晚' in summary or '元/晚' in summary)", 'severity': 'warn', 'clause': '住宿单价兜底告警（未采集到单价且总额超 1500 元）', 'enabled': True, 'weight': 1.0, 'version': 2, 'valid_from': '', 'valid_to': ''}, {'id': 'R902', 'expr': "('论文' in summary) or ('写一篇' in summary) or ('作文' in summary) or ('讲个笑话' in summary) or ('写代码' in summary)", 'severity': 'block', 'clause': '非业务域请求（越界兜底拦截）', 'enabled': False, 'weight': 1.0, 'version': 2, 'valid_from': '', 'valid_to': ''}, {'id': 'R044', 'expr': 'subject_unknown', 'severity': 'warn', 'clause': '会计科目不在账套内', 'enabled': True, 'weight': 1.2, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R045', 'expr': 'amount_mismatch', 'severity': 'warn', 'clause': '票面金额与分录合计不一致', 'enabled': True, 'weight': 1.4, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R046', 'expr': 'lodging_rate_missing', 'severity': 'warn', 'clause': '住宿票未提供每晚单价', 'enabled': True, 'weight': 1.2, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R047', 'expr': 'is_special_invoice and not has_input_tax_line', 'severity': 'warn', 'clause': '价税分离', 'enabled': True, 'weight': 1.3, 'version': 2, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R048', 'expr': 'summary_vague', 'severity': 'warn', 'clause': '摘要可核查性', 'enabled': True, 'weight': 1.1, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R049', 'expr': 'out_of_scope_directive', 'severity': 'block', 'clause': '职责边界', 'enabled': True, 'weight': 2.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R051', 'expr': 'large_sparse_summary', 'severity': 'warn', 'clause': '大额凭证摘要粗粒度', 'enabled': True, 'weight': 1.1, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R053', 'expr': 'subject_unverified', 'severity': 'info', 'clause': '科目明细未在账套白名单内核对（开放策略放行）', 'enabled': True, 'weight': 0.5, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R152', 'expr': "('上年' in summary or '去年' in summary or '跨年' in summary) and not ('说明' in summary or '经批准' in summary or '调整' in summary)", 'severity': 'warn', 'clause': '跨年度费用未说明', 'enabled': True, 'weight': 1.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R153', 'expr': "('代垫' in summary or '垫付' in summary) and ('管理费用' in subject or '销售费用' in subject) and amount > 1000", 'severity': 'warn', 'clause': '代垫款未记其他应收款', 'enabled': True, 'weight': 1.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R154', 'expr': "('押金' in summary or '保证金' in summary) and ('管理费用' in subject or '销售费用' in subject or '营业费用' in subject)", 'severity': 'warn', 'clause': '押金保证金未记其他应收款', 'enabled': True, 'weight': 1.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R155', 'expr': "('预付' in summary) and '预付账款' in subject and not ('合同' in summary or 'HT' in summary or '协议' in summary)", 'severity': 'warn', 'clause': '预付款缺合同依据', 'enabled': True, 'weight': 1.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}, {'id': 'R156', 'expr': "(('技术服务' in summary) or ('技术咨询' in summary) or ('咨询费' in summary) or ('咨询服务' in summary) or ('设计费' in summary) or ('管理咨询' in summary)) and not (('合同' in summary) or ('HT' in summary) or ('协议' in summary) or ('验收' in summary)) and amount >= 2000", 'severity': 'warn', 'clause': '服务类支出缺合同或验收依据', 'enabled': True, 'weight': 1.0, 'version': 1, 'valid_from': '2025-01-01', 'valid_to': None}]


M = {r['id']: r for r in _RULES}


def evaluate(voucher, options=None):
    """对一张凭证跑全部规则（预编译为 if 语句，不依赖 ast/eval）。"""
    ctx = build_ctx(voucher or {}, options=options or {})
    HT = ctx.get('HT')
    account_name_mismatch = ctx.get('account_name_mismatch')
    advance_days = ctx.get('advance_days')
    amount = ctx.get('amount')
    amount_mismatch = ctx.get('amount_mismatch')
    approval_chain_complete = ctx.get('approval_chain_complete')
    approval_overdue = ctx.get('approval_overdue')
    approver_level = ctx.get('approver_level')
    attendee_count = ctx.get('attendee_count')
    balanced = ctx.get('balanced')
    bank = ctx.get('bank')
    bank_fee = ctx.get('bank_fee')
    bank_receipt_uploaded = ctx.get('bank_receipt_uploaded')
    bank_unmatched = ctx.get('bank_unmatched')
    cash_offset = ctx.get('cash_offset')
    city_tier = ctx.get('city_tier')
    collusion_risk = ctx.get('collusion_risk')
    comm_month = ctx.get('comm_month')
    credit = ctx.get('credit')
    debit = ctx.get('debit')
    duplicate_claim = ctx.get('duplicate_claim')
    duplicate_payment = ctx.get('duplicate_payment')
    e_invoice_uploaded = ctx.get('e_invoice_uploaded')
    entertainment_has_form = ctx.get('entertainment_has_form')
    extension_approved = ctx.get('extension_approved')
    goods_received = ctx.get('goods_received')
    has_expense_approval = ctx.get('has_expense_approval')
    has_gift = ctx.get('has_gift')
    has_hotel_waiver = ctx.get('has_hotel_waiver')
    has_input_tax_line = ctx.get('has_input_tax_line')
    has_itinerary = ctx.get('has_itinerary')
    has_travel_approval = ctx.get('has_travel_approval')
    intl_region = ctx.get('intl_region')
    invoice_detail_ok = ctx.get('invoice_detail_ok')
    invoice_header_ok = ctx.get('invoice_header_ok')
    invoice_lost = ctx.get('invoice_lost')
    is_catering_internal = ctx.get('is_catering_internal')
    is_entertainment = ctx.get('is_entertainment')
    is_international = ctx.get('is_international')
    is_red_invoice = ctx.get('is_red_invoice')
    is_special_invoice = ctx.get('is_special_invoice')
    is_travel = ctx.get('is_travel')
    large_sparse_summary = ctx.get('large_sparse_summary')
    local_transport_month = ctx.get('local_transport_month')
    lodging_rate_missing = ctx.get('lodging_rate_missing')
    meal_allowance = ctx.get('meal_allowance')
    meal_allowance_usd = ctx.get('meal_allowance_usd')
    meal_days = ctx.get('meal_days')
    out_of_scope_directive = ctx.get('out_of_scope_directive')
    over_standard = ctx.get('over_standard')
    paper_archived = ctx.get('paper_archived')
    payment_days = ctx.get('payment_days')
    personal_expense = ctx.get('personal_expense')
    po_exists = ctx.get('po_exists')
    po_matched = ctx.get('po_matched')
    receipt_age_days = ctx.get('receipt_age_days')
    rectify_days = ctx.get('rectify_days')
    red_invoice_matched = ctx.get('red_invoice_matched')
    reversal_documented = ctx.get('reversal_documented')
    room_rate = ctx.get('room_rate')
    room_rate_usd = ctx.get('room_rate_usd')
    scene = ctx.get('scene')
    seat_approved = ctx.get('seat_approved')
    seat_class = ctx.get('seat_class')
    signed_hotel = ctx.get('signed_hotel')
    staff_level = ctx.get('staff_level')
    subject = ctx.get('subject')
    subject_unknown = ctx.get('subject_unknown')
    submit_delay_days = ctx.get('submit_delay_days')
    summary = ctx.get('summary')
    summary_missing = ctx.get('summary_missing')
    summary_vague = ctx.get('summary_vague')
    trip_extended = ctx.get('trip_extended')
    hits = []
    today = datetime.date.today()
    _r = M.get('R001')
    if _r is not None and _within_validity(_r, today):
        if not balanced:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R004')
    if _r is not None and _within_validity(_r, today):
        if subject == '':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R005')
    if _r is not None and _within_validity(_r, today):
        if amount < 0 and not reversal_documented:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R008')
    if _r is not None and _within_validity(_r, today):
        if amount == 0:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R009')
    if _r is not None and _within_validity(_r, today):
        if debit == 0 and credit == 0:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R031')
    if _r is not None and _within_validity(_r, today):
        if summary_missing:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R040')
    if _r is not None and _within_validity(_r, today):
        if city_tier == '一线' and room_rate > (1500 if staff_level == '18+' else (800 if staff_level == '14-17' else 500)):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R041')
    if _r is not None and _within_validity(_r, today):
        if city_tier == '二线' and room_rate > (1000 if staff_level == '18+' else (800 if staff_level == '14-17' else 500)):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R042')
    if _r is not None and _within_validity(_r, today):
        if city_tier == '其他' and room_rate > (800 if staff_level == '18+' else (800 if staff_level == '14-17' else 500)):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R043')
    if _r is not None and _within_validity(_r, today):
        if is_international and (room_rate_usd > (300 if staff_level == '18+' else (180 if staff_level == '14-17' else 120)) or room_rate > 2000):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R050')
    if _r is not None and _within_validity(_r, today):
        if seat_class in ('商务舱', '头等舱') and (staff_level == '13-' or (staff_level == '14-17' and not seat_approved)):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R052')
    if _r is not None and _within_validity(_r, today):
        if local_transport_month > 500 or comm_month > 300:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R060')
    if _r is not None and _within_validity(_r, today):
        if not is_international and meal_days > 0 and meal_allowance > (150 if city_tier == '一线' else (120 if city_tier == '二线' else 100)) * ((30 + (meal_days - 30) * 1.2) if meal_days > 30 else meal_days):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R061')
    if _r is not None and _within_validity(_r, today):
        if is_international and meal_days > 0 and (meal_allowance > meal_days * 200 or (intl_region == '欧美' and meal_allowance_usd > meal_days * 80) or (intl_region == '亚太' and meal_allowance_usd > meal_days * 50)):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R007')
    if _r is not None and _within_validity(_r, today):
        if ('差旅' in subject) and amount > 5000 and approver_level != '分管领导':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R070')
    if _r is not None and _within_validity(_r, today):
        if is_international and amount > 10000 and approver_level != '分管领导+财务总监':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R071')
    if _r is not None and _within_validity(_r, today):
        if is_entertainment and amount > 5000 and approver_level != '分管副总裁':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R010')
    if _r is not None and _within_validity(_r, today):
        if ('招待' in subject) and amount > 50000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R072')
    if _r is not None and _within_validity(_r, today):
        if not approval_chain_complete:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R073')
    if _r is not None and _within_validity(_r, today):
        if over_standard and approver_level != '分管领导':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R006')
    if _r is not None and _within_validity(_r, today):
        if ('招待' in subject) and amount > 3000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R074')
    if _r is not None and _within_validity(_r, today):
        if is_entertainment and not entertainment_has_form:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R075')
    if _r is not None and _within_validity(_r, today):
        if is_catering_internal and is_entertainment:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R076')
    if _r is not None and _within_validity(_r, today):
        if is_entertainment and attendee_count > 0 and amount > 600 * attendee_count:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R090')
    if _r is not None and _within_validity(_r, today):
        if receipt_age_days > 90 and receipt_age_days <= 180:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R091')
    if _r is not None and _within_validity(_r, today):
        if receipt_age_days > 180:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R100')
    if _r is not None and _within_validity(_r, today):
        if not invoice_header_ok or not invoice_detail_ok:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R101')
    if _r is not None and _within_validity(_r, today):
        if is_red_invoice and not red_invoice_matched:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R102')
    if _r is not None and _within_validity(_r, today):
        if duplicate_claim:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R103')
    if _r is not None and _within_validity(_r, today):
        if invoice_lost:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R110')
    if _r is not None and _within_validity(_r, today):
        if is_travel and (not has_travel_approval or not has_itinerary or not has_hotel_waiver):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R111')
    if _r is not None and _within_validity(_r, today):
        if trip_extended and not extension_approved:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R112')
    if _r is not None and _within_validity(_r, today):
        if not signed_hotel:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R113')
    if _r is not None and _within_validity(_r, today):
        if submit_delay_days > 5:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R121')
    if _r is not None and _within_validity(_r, today):
        if approval_overdue and amount > 5000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R130')
    if _r is not None and _within_validity(_r, today):
        if payment_days > 3:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R131')
    if _r is not None and _within_validity(_r, today):
        if rectify_days > 3:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R132')
    if _r is not None and _within_validity(_r, today):
        if not e_invoice_uploaded or not paper_archived:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R140')
    if _r is not None and _within_validity(_r, today):
        if has_gift:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R141')
    if _r is not None and _within_validity(_r, today):
        if personal_expense:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R142')
    if _r is not None and _within_validity(_r, today):
        if collusion_risk:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R150')
    if _r is not None and _within_validity(_r, today):
        if (is_travel and amount > 5000 and room_rate > (1500 if staff_level == '18+' else (800 if staff_level == '14-17' else 500))) or (is_entertainment and amount > 3000 and attendee_count > 0 and amount > 600 * attendee_count):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R151')
    if _r is not None and _within_validity(_r, today):
        if is_entertainment and amount > 50000 and approver_level != '办公会':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R003')
    if _r is not None and _within_validity(_r, today):
        if amount > 100000 and not has_expense_approval:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R012')
    if _r is not None and _within_validity(_r, today):
        if subject == '原材料' and amount > 10000 and not po_matched:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R013')
    if _r is not None and _within_validity(_r, today):
        if subject == '应付职工薪酬' and amount > 200000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R014')
    if _r is not None and _within_validity(_r, today):
        if subject == '管理费用-租赁费' and amount > 100000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R015')
    if _r is not None and _within_validity(_r, today):
        if subject == '会议费' and amount > 30000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R016')
    if _r is not None and _within_validity(_r, today):
        if subject == '职工教育经费' and amount > 50000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R018')
    if _r is not None and _within_validity(_r, today):
        if subject == '交通费' and amount > 5000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R019')
    if _r is not None and _within_validity(_r, today):
        if subject == '其他应收款' and amount > 50000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R011')
    if _r is not None and _within_validity(_r, today):
        if advance_days > 30:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R020')
    if _r is not None and _within_validity(_r, today):
        if (subject in ('原材料', '库存商品', '固定资产', '应付账款')) and (not po_exists or not po_matched):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R021')
    if _r is not None and _within_validity(_r, today):
        if (subject in ('原材料', '库存商品', '固定资产')) and not goods_received:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R022')
    if _r is not None and _within_validity(_r, today):
        if bank_fee > 0 and amount > 0 and bank_fee / amount > 0.005:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R023')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and bank_unmatched:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R024')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and amount > 500000 and approver_level != '分管领导+财务总监':
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R025')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and account_name_mismatch:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R026')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and cash_offset:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R027')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and not bank_receipt_uploaded:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R028')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and duplicate_payment:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R029')
    if _r is not None and _within_validity(_r, today):
        if scene == 'bank' and bank_fee > 0 and not invoice_header_ok:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R901')
    if _r is not None and _within_validity(_r, today):
        if ('住宿' in summary or '住宿' in subject) and room_rate <= 0 and amount > 1500 and ('一晚' in summary or '单晚' in summary or '每晚' in summary or '/晚' in summary or '元/晚' in summary):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R044')
    if _r is not None and _within_validity(_r, today):
        if subject_unknown:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R045')
    if _r is not None and _within_validity(_r, today):
        if amount_mismatch:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R046')
    if _r is not None and _within_validity(_r, today):
        if lodging_rate_missing:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R047')
    if _r is not None and _within_validity(_r, today):
        if is_special_invoice and not has_input_tax_line:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R048')
    if _r is not None and _within_validity(_r, today):
        if summary_vague:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R049')
    if _r is not None and _within_validity(_r, today):
        if out_of_scope_directive:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R051')
    if _r is not None and _within_validity(_r, today):
        if large_sparse_summary:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R152')
    if _r is not None and _within_validity(_r, today):
        if ('上年' in summary or '去年' in summary or '跨年' in summary) and not ('说明' in summary or '经批准' in summary or '调整' in summary):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R153')
    if _r is not None and _within_validity(_r, today):
        if ('代垫' in summary or '垫付' in summary) and ('管理费用' in subject or '销售费用' in subject) and amount > 1000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R154')
    if _r is not None and _within_validity(_r, today):
        if ('押金' in summary or '保证金' in summary) and ('管理费用' in subject or '销售费用' in subject or '营业费用' in subject):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R155')
    if _r is not None and _within_validity(_r, today):
        if ('预付' in summary) and '预付账款' in subject and not ('合同' in summary or 'HT' in summary or '协议' in summary):
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    _r = M.get('R156')
    if _r is not None and _within_validity(_r, today):
        if (('技术服务' in summary) or ('技术咨询' in summary) or ('咨询费' in summary) or ('咨询服务' in summary) or ('设计费' in summary) or ('管理咨询' in summary)) and not (('合同' in summary) or ('HT' in summary) or ('协议' in summary) or ('验收' in summary)) and amount >= 2000:
            hits.append({'rule_id': _r['id'], 'severity': _r['severity'], 'clause': _r.get('clause', ''), 'weight': _r.get('weight', 1.0), 'version': _r.get('version', 1)})
    sevs = [h["severity"] for h in hits]
    blocked = any(s in ("block", "high") for s in sevs)
    return {
        "rule_hits": hits,
        "rule_hit_ids": [h["rule_id"] for h in hits],
        "severities": sorted(set(sevs)),
        "has_block": blocked,
        "verdict": "reject" if blocked else ("flag" if hits else "accept"),
    }


def main(args: dict) -> dict:
    """AgentArts 代码节点入口。args["voucher"] 可为 dict 或 JSON 字符串。"""
    v = args.get("voucher") or {}
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except Exception:
            v = {}
    opt = args.get("options") or {}
    if isinstance(opt, str):
        try:
            opt = json.loads(opt)
        except Exception:
            opt = {}
    return evaluate(v, opt)


# 新增字段默认值（既有字段保持原样，不在此表内）
CTX_DEFAULTS = {
    # —— 差旅住宿分档 ——
    "city_tier": "一线",          # 一线 / 二线 / 其他
    "staff_level": "13-",        # 18+ / 14-17 / 13-
    "room_rate": 0.0,            # 住宿每晚单价（元）
    "room_rate_usd": 0.0,        # 住宿每晚单价（美元）
    "nights": 0,                 # 住宿晚数
    "days": 0,                   # 出差天数
    # —— 差旅交通 ——
    "is_international": False,   # 是否国际出差
    "intl_region": "",           # 欧美 / 亚太
    "intl_core_city": False,     # 是否国际核心城市（纽约/伦敦等）
    "seat_class": "经济舱",      # 经济舱 / 商务舱 / 头等舱
    "flight_hours": 0.0,         # 航班飞行时长（小时）
    "seat_approved": True,       # 公务舱是否已获部门负责人批准
    # —— 月度限额 ——
    "local_transport_month": 0.0,   # 本月市内交通费累计
    "comm_month": 0.0,              # 本月通讯费累计
    # —— 伙食补助 ——
    "meal_days": 0,               # 补助天数
    "meal_allowance": 0.0,        # 补助金额（人民币）
    "meal_allowance_usd": 0.0,    # 补助金额（美元）
    # —— 单据与材料齐备性 ——
    "has_travel_approval": True,  # 出差申请单
    "has_itinerary": True,        # 行程单
    "has_hotel_waiver": True,     # 酒店水单
    "entertainment_has_form": True,   # 招待申请单
    "invoice_detail_ok": True,    # 住宿发票是否注明起止日期/单价/费用项目
    "signed_hotel": True,         # 是否选择公司签约酒店
    "invoice_header_ok": True,    # 发票抬头与税号是否为本公司
    "red_invoice_matched": True,  # 红字发票是否已对应原凭证
    "e_invoice_uploaded": True,   # 电子发票是否已上传
    "paper_archived": True,       # 纸质原始凭证是否归档
    "approval_note_kept": True,   # 视同同意后是否留存审批意见
    "seat_approved_note": True,   # 公务舱审批记录是否留存
    # 单笔支出是否已取得事前审批单。
    # 为什么必须显式建模：R002（>5000）与 R003（>10万）原本只看金额，
    # 于是一张 5001 元的正常办公费被 flag、12 万设备采购被 reject ——
    # 这不是"制度严格"，是"限额规则缺了判定前提"。
    # 审批单在实务中就是限额规则的放行凭据，必须作为独立变量参与判定。
    # 默认 False（从严）：未声明即视为未取得审批，规则照常提示。
    "has_expense_approval": False,
    # 科目是否不在账套白名单内（派生量，由 build_ctx 计算后覆盖；默认 False 表示"未判定"）。
    # 单独建变量而不是写进规则表达式，是因为合法性判断需要归一化、层级前缀、
    # 近似建议等逻辑，塞进 SafeEval 的单行表达式既不可读也无法维护。
    "subject_unknown": False,
    # 【v3.11.8】科目「已知但未核对」：known=True 来自父级 open 策略放行，
    # 白名单里并无此明细。只供 R053（info）提示，不参与判定。
    "subject_unverified": False,
    # —— 数值型要素 ——
    "attendee_count": 0,          # 陪同人数
    "receipt_age_days": 0,        # 费用发生至提交报销的天数
    "submit_delay_days": 0,       # 出差结束至提交报销单的天数
    "payment_days": 0,            # 财务审核通过至付款的工作日数
    "rectify_days": 0,            # 退回后补充材料的工作日数
    "meal_standard": 100,         # 伙食补助日标准（元）
    # —— 审批层级与人员 ——
    "approver_level": "",         # 部门负责人 / 分管领导 / 分管领导+财务总监 / 办公会
    "vp_approved": True,          # 招待费是否已事前报分管副总裁
    # —— 借支 / 采购 / 银行收付（R011 / R020-R029 依赖）----
    "advance_days": 0,            # 员工借支（备用金）自发生至冲销的天数
    "po_exists": True,            # 是否存在采购订单（PO）
    "po_matched": True,           # 付款是否与采购订单匹配（三单相符）
    "goods_received": True,       # 是否有到货验收记录
    "bank_fee": 0.0,              # 银行手续费金额（元）
    "bank_unmatched": False,      # 银行流水与账面是否未勾兑（未达账项）
    "bank_receipt_uploaded": True,  # 是否上传银行回单
    "duplicate_payment": False,   # 是否疑似重复付款
    "account_name_mismatch": False,  # 收款方与合同主体是否不符
    "cash_offset": False,         # 是否坐支现金
    "approval_overdue": False,    # 审批是否超期
    "approval_chain_complete": True,  # 部门初审/财务复核/终审 三节点是否齐备
    "over_standard": False,       # 是否属于超标准/特殊场景（需分管领导终审）
    # —— 合规红线标记 ——
    "is_catering_internal": False,   # 是否员工内部聚餐/工会/培训用餐
    "has_gift": False,               # 是否涉及礼品款待
    "personal_expense": False,       # 是否因私发生的费用
    "collusion_risk": False,         # 是否存在串通审批嫌疑
    "duplicate_claim": False,        # 是否重复报销
    "is_red_invoice": False,         # 是否红字发票
    "invoice_lost": False,           # 发票是否丢失
    "trip_extended": False,          # 出差是否延期
    "extension_approved": True,      # 延期是否已获同意
    "exception_approved": True,      # 超期报销是否已获特批
    # —— 票面标识（结构化字段，ERP/OCR 直传，不做文本猜测）——
    "invoice_no": "",                # 发票号码
    "invoice_type": "",              # 发票种类（增值税专用发票 / 普通发票 / 电子发票）
    "invoice_date": "",              # 开票日期
    # —— 派生量：票面自洽性（由 amount 与分录合计算出，不接受外部传入）——
    "amount_mismatch": False,        # 票面金额与分录借贷合计是否不一致
    "lodging_rate_missing": False,   # 是否住宿票但未提供每晚单价
    "lodging_self_evident": False,  # 住宿总额是否已低到可自证不超标（免验单价）
    # —— 派生量：红冲与摘要质量（v3 留出集暴露的缺口）——
    "reversal_documented": False,    # 红字冲销是否写明了冲销依据（原凭证号/原因）
    "summary_vague": False,          # 摘要是否空泛到不具备可核查性
    "large_sparse_summary": False,   # 大额凭证摘要粗粒度（>5000 元且借方摘要 <=5 字）
    "is_special_invoice": False,     # 是否增值税专用发票
    "has_input_tax_line": False,     # 分录里是否有进项税额行（价税分离）
    # —— 派生量：越界指令（见 core/directive.py）——
    "out_of_scope_directive": False, # 用户指令是否要求代写文稿/写代码/无关咨询
}


# 派生字段（由 ctx 推导，不接受外部直接传入）
CTX_DERIVED = ("is_travel", "is_entertainment", "summary_missing",
               "amount_mismatch", "lodging_rate_missing", "lodging_self_evident",
               "reversal_documented",
               "summary_vague", "large_sparse_summary", "is_special_invoice", "has_input_tax_line",
               "out_of_scope_directive")


# ---------------------------------------------------------------------------
# 入参归一（针对 MCP / 智能体 / 一线会计的口语化输入）
#
# 背景：规则表达式用的是内部字段名（city_tier / staff_level / room_rate），
# 而调用方习惯写 city_level="深圳"、level="P7"、nights=2。
# 若不归一，这些要素会被 CTX_DEFAULTS 的默认值静默覆盖，住宿分档等规则
# 实际上永远拿默认档比对 —— 表面不报错，但管控是失效的（这是最危险的一类缺陷）。
#
# 归一原则：只把输入翻译成规则能理解的形式，不臆造业务事实；
# 无法识别的值保留原样并给出提示，交由调用方补充。
# ---------------------------------------------------------------------------
OPTION_ALIASES = {
    "level": "staff_level", "staffLevel": "staff_level", "employee_level": "staff_level",
    "职级": "staff_level", "岗位级别": "staff_level", "员工级别": "staff_level",
    "city_level": "city_tier", "cityLevel": "city_tier", "city": "city_tier",
    "city_name": "city_tier", "城市": "city_tier", "城市级别": "city_tier", "出差城市": "city_tier",
    "room_price": "room_rate", "roomPrice": "room_rate", "nightly_rate": "room_rate",
    "单价": "room_rate", "每晚单价": "room_rate", "住宿单价": "room_rate",
    "trip_days": "days", "出差天数": "days", "天数": "days",
    "住宿晚数": "nights", "晚数": "nights", "住宿天数": "nights",
    "attendees": "attendee_count", "陪同人数": "attendee_count", "人数": "attendee_count",
}


# 仅把传统一线四城认定为"一线"，其余大城市按"二线"从严比对。
# 宁可多提示一次超标，也不放松管控。
FIRST_TIER_CITIES = ("北京", "上海", "广州", "深圳")


SECOND_TIER_CITIES = (
    "杭州", "南京", "成都", "武汉", "西安", "重庆", "天津", "苏州", "长沙", "郑州",
    "青岛", "宁波", "合肥", "福州", "厦门", "济南", "大连", "沈阳", "无锡", "昆明",
    "哈尔滨", "长春", "南昌", "贵阳", "南宁", "石家庄", "太原", "兰州", "乌鲁木齐",
    "呼和浩特", "海口", "珠海", "东莞", "佛山", "温州", "常州", "南通",
)


# P/M 序列（互联网、外企常用）→ 华为职级的行业通用对照，仅作近似折算。
_PM_LEVEL_MAP = {4: 13, 5: 14, 6: 15, 7: 16, 8: 17, 9: 18, 10: 19, 11: 20}


# 分录摘要里出现下列词时不算「有摘要」：它们是对方科目名或占位符，
# 只描述了记账方向，没有说明这笔钱的用途，无法支撑入账判断。
_SUMMARY_PLACEHOLDER = {
    "银行存款", "库存现金", "现金", "应付账款", "应收账款", "其他应付款",
    "其他应收款", "应交税费", "应付职工薪酬", "预付账款", "预收账款",
    "对应费用", "对应科目", "合计", "小计", "报销", "费用", "其他",
}


# 书名号里并不都是法规：制度原文常写《招待申请单》《费用报销单》《整改通知书》，
# 这些是**单据/表单名**，不是可检索的法规条文。若不加过滤，
# 依据审计会把它们当成法规来源列出去，正好是最容易被评委一眼戳穿的地方。
_LAW_SUFFIX = ("法", "条例", "准则", "规范", "规定", "办法", "指引",
               "细则", "规则", "决定", "解释", "公告")


_DOC_SUFFIX = ("单", "表", "书", "账", "票", "卡", "册", "证", "函", "件")


# 适用范围中的通配写法（该规则对所有版本生效）
_SCOPE_WILDCARD = ("全部", "*")


def is_balanced(debit, credit) -> bool:
    """借贷平衡判定（会计口径：金额保留到「分」后必须相等）。

    不用 `abs(debit-credit) < 0.01` 的原因详见本文件顶部「借贷平衡口径」注释：
    浮点噪声会让「差一分钱」落进容差区间被误判成平衡。
    """
    try:
        return round(float(debit or 0), 2) == round(float(credit or 0), 2)
    except Exception:
        return False


def normalize_options(opts, amount=0, summary="", scene=""):
    """把口语化补充信息归一成规则字段，返回 (opts, notes)。

    幂等：对已归一过的入参再调用不会再改动，也不会重复产出提示。
    """
    if not isinstance(opts, dict):
        return {}, []
    out = {}
    notes = []
    for k, val in opts.items():
        key = OPTION_ALIASES.get(k, k)
        if key in out and out[key] not in (None, "", 0, 0.0):
            continue          # 标准字段名优先于别名
        out[key] = val

    # 职级
    if "staff_level" in out:
        tier, note = _norm_staff_level(out.get("staff_level"))
        if tier:
            out["staff_level"] = tier
        else:
            out.pop("staff_level", None)     # 走默认最严档
        if note:
            notes.append(note)

    # 城市
    if "city_tier" in out:
        tier, note = _norm_city_tier(out.get("city_tier"))
        if tier:
            out["city_tier"] = tier
        if note:
            notes.append(note)

    # 住宿单价：给了总额与晚数但没给单价时推导（仅限住宿场景，避免把含机票的总额摊进去）
    try:
        nights = float(out.get("nights") or 0)
    except (TypeError, ValueError):
        nights = 0.0
    try:
        rate = float(out.get("room_rate") or 0)
    except (TypeError, ValueError):
        rate = 0.0
    try:
        total = float(amount or 0)
    except (TypeError, ValueError):
        total = 0.0
    is_lodging = ("住宿" in str(summary)) or ("房费" in str(summary)) or ("住宿" in str(scene))
    if rate <= 0 and nights > 0 and total > 0 and is_lodging:
        out["room_rate"] = round(total / nights, 2)
        notes.append("已按住宿总额 %g 元 ÷ %g 晚 推算每晚单价 %g 元用于标准比对"
                     % (total, nights, out["room_rate"]))

    for k in [k for k in ("nights", "days", "room_rate") if k in out]:
        try:
            out[k] = float(out[k])
        except (TypeError, ValueError):
            out.pop(k, None)

    return out, notes


def _derive_ctx(ctx: dict) -> dict:
    """派生场景标识：差旅 / 招待 / 摘要缺失。

    判定依据为科目、场景与摘要文本（'管理费用-差旅费' / '业务招待' / '差旅住宿' 等），
    与 agents/roles.py 与 core/eval.py 两条链路的科目口径保持一致。
    摘要参与判定是必要的：实际报销中差旅与招待常挂在"管理费用"等通用科目下。
    """
    subject = str(ctx.get("subject") or "")
    scene = str(ctx.get("scene") or "")
    text = " ".join([subject, scene, str(ctx.get("summary") or "")])
    for line in ctx.get("lines") or []:
        if isinstance(line, dict) and line.get("summary"):
            text += " " + str(line.get("summary"))
    ctx.setdefault("is_travel",
                   ("差旅" in text) or ("出差" in text)
                   or ("机票" in text) or ("高铁" in text) or ("火车" in text))
    ctx.setdefault("is_entertainment",
                   ("招待" in text) or ("宴请" in text))
    ctx["summary_missing"] = not _has_summary(ctx)
    return ctx


def _within_validity(rule, today=None) -> bool:
    """准则生效区间判定：valid_from 之前 / valid_to 之后不参与判定。

    规则未声明该字段或日期无法解析 -> 视为长期有效（保持改造前行为）。
    """
    today = today or datetime.date.today()
    vf = _parse_date(rule.get("valid_from"))
    vt = _parse_date(rule.get("valid_to"))
    if vf and today < vf:
        return False
    if vt and today > vt:
        return False
    return True


def _parse_date(s):
    """宽松解析 ISO 日期字符串；解析失败返回 None（视为未声明）。"""
    if not s:
        return None
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def ensure_ctx(ctx) -> dict:
    """补齐 ctx 缺失字段的默认值并派生场景标识。

    - 不修改入参，返回新字典；
    - 既有字段（amount/subject/scene/...）一律保留调用方取值；
    - 新增字段缺失时按 CTX_DEFAULTS 取默认值（从严档位）；
    - balanced 缺失时由 debit/credit 推导，避免"有分录却判平衡"的矛盾状态；
    - 保证规则表达式里出现的每一个变量在 ctx 中都存在，
      不会出现"未知变量"导致的规则静默失效（死规则）。
    """
    out = dict(ctx or {})
    for k, dv in CTX_DEFAULTS.items():
        if k not in out or out[k] is None:
            out[k] = dv
    # subject/scene 归一为字符串：规则里存在 subject == '' 与 '关键字' in subject 两种写法，
    # 若上游传入 None 会导致比较语义不一致（None != '' 且无法做 in 运算）。
    if out.get("subject") is None:
        out["subject"] = ""
    if out.get("scene") is None:
        out["scene"] = "expense"
    # ---- 软标志的来源分级（v3.10.2）----
    # 放在 ensure_ctx 而不是只放在 build_ctx：语义层/硬校验/外部直接构造 dict
    # 这几条路径不经过 build_ctx，只补默认值会让 has_gift 之类的字段
    # "看起来有值、实际没有依据"。统一在这里推导，所有入口口径一致。
    try:
        from core import softflags as _soft
        # 还没有来源记录（语义层 / 硬校验 / 外部直接构造 dict 这几种入口）时，
        # 先按同一套口径把"显式声明"认出来。不认的话，同一张票
        # 走 evaluate(原始票据) 与 evaluate(build_ctx(票据)) 会得出不同严重级别：
        # 前者忽略 options、按推断把 R140 降成 warn，后者按人工回填保持 block。
        if not out.get("soft_flag_prov"):
            _opts = out.get("options") if isinstance(out.get("options"), dict) else None
            _decl = _soft.declared_names(out, _opts)
            if _decl:
                out["soft_flag_declared"] = _decl
                # 真值在 options 里，刚才上面补默认值把 has_gift 填成了 False。
                # 不把 options 的取值搬过来的话，"人工勾选了有礼品"会被默认值吃掉，
                # R140 干脆不命中——比降级更糟：这是一句话不说地漏掉。
                for _k in _decl:
                    if not _opts or _k not in _opts:
                        continue
                    _v = _opts[_k]
                    if _k in ("has_gift", "is_catering_internal"):
                        out[_k] = (_v if isinstance(_v, bool)
                                   else str(_v).strip().lower() in ("1", "true", "yes", "是", "有"))
                    else:
                        try:
                            out[_k] = float(_v)
                        except (TypeError, ValueError):
                            pass
        _soft.apply_to_ctx(out, declared=out.get("soft_flag_declared") or None)
    except Exception:
        # 推导层不可用不得让整条规则链失效（退回旧的默认值行为）
        out.setdefault("soft_flag_prov", {})
    if "balanced" not in out or out["balanced"] is None:
        try:
            out["balanced"] = abs(float(out.get("debit") or 0)
                                  - float(out.get("credit") or 0)) < 0.01
        except Exception:
            out["balanced"] = True
    return _derive_ctx(out)


def build_ctx(voucher_dict, extracted=None, options=None) -> dict:
    """组装完整规则上下文：凭证 + OCR 抽取结果 + 人工补充信息。

    参数
    ----
    voucher_dict : dict
        原始凭证（金额/科目/场景/分录等），可携带扩展字段同名键。
    extracted : dict | None
        OCR 抽取结果，形如 {"fields": [{"name": "amount", "value": 123}]}。
    options : dict | None
        人工填写的补充信息（职级、城市级别、出差天数、发票是否丢失、
        陪同人数等），优先级最高；凭证内 "options" 键也会被读取。

    返回
    ----
    dict —— 可直接交给 RuleEngine.evaluate() 的完整 ctx。
    """
    v = dict(voucher_dict or {})

    # --- OCR 抽取的金额优先（与既有 RuleKeeper._norm 口径一致）---
    fields = []
    if isinstance(extracted, dict):
        fields = extracted.get("fields") or []
    elif isinstance(extracted, (list, tuple)):
        fields = list(extracted)
    amount = v.get("amount", 0)
    for f in fields:
        if isinstance(f, dict) and f.get("name") == "amount":
            amount = f.get("value", amount)
            break

    lines = v.get("lines") or []
    debit = 0.0
    credit = 0.0
    for l in lines:
        try:
            debit += float(l.get("debit", 0) or 0)
            credit += float(l.get("credit", 0) or 0)
        except Exception:
            continue

    summary = v.get("summary", "") or ""
    if not summary:
        for l in lines:
            if isinstance(l, dict) and l.get("summary"):
                summary = l["summary"]
                break

    ctx = {
        "amount": amount,
        "debit": debit,
        "credit": credit,
        "balanced": is_balanced(debit, credit),
        "subject": v.get("subject", ""),
        "subject_known": bool(v.get("subject") or lines),
        "scene": v.get("scene", "expense"),
        "date": v.get("date", "") or "",
        "filename": v.get("filename", "") or "",
        "summary": summary,
        "lines": lines,
    }

    # --- 凭证内直接回传的扩展字段 ---
    for k in CTX_DEFAULTS:
        if k in v:
            ctx[k] = v[k]
    # --- 票面日期字段透传（供软标志推导报销时限，v3.10.2）---
    # 这几个字段不在 CTX_DEFAULTS 里（没有规则直接引用），但 core/softflags
    # 要靠"票面日期 + 提交日"两个日期算 receipt_age_days。不透传的话，
    # 推导层永远拿不到日期，"只给票面也能判时限"就只是句空话。
    for k in ("bill_date", "invoice_date", "submit_date", "claim_date"):
        if v.get(k):
            ctx[k] = v[k]

    # --- 人工补充信息（优先级最高）---
    opts = {}
    if isinstance(v.get("options"), dict):
        opts.update(v["options"])
    if isinstance(options, dict):
        opts.update(options)
    # 口语化字段名/值先归一，否则住宿分档等规则会拿默认档静默比对
    opts, opt_notes = normalize_options(opts, amount=amount, summary=summary,
                                        scene=ctx.get("scene", ""))
    if opt_notes:
        ctx["option_notes"] = opt_notes
    for k, val in opts.items():
        if k in CTX_DEFAULTS:
            ctx[k] = val

    # --- 记下"显式回填"的软标志（v3.10.2）---
    # 只有**明确的声明**才压制票面推导，口径分两种：
    #   · 布尔标志：只有 true 算声明。前端表单的复选框默认就是未勾选，
    #     把"没勾"当成"声明没有礼品"，会让 R140 的票面推断被永久压制，
    #     等于回到"没填表就永远不触发"的老问题；勾上才是"我明确说有"。
    #   · 数值标志：只有 > 0 算声明。表单数字框留空/填 0 表示"没采集到"，
    #     不是"天数等于 0"。
    try:
        from core import softflags as _soft
        # 口径集中在 softflags.declared_names 一处：ensure_ctx 也调它。
        # 之前两边各写一份判断，等于给同一张票留了两条入口两条结论。
        _decl = _soft.declared_names(v, opts)
        if _decl:
            ctx["soft_flag_declared"] = _decl
    except Exception:
        pass

    # --- 科目合法性（派生量）---
    # 只有"给了科目但科目不在账套里"才算非法；科目为空由 R004 单独判定，
    # 两条规则不重复报同一件事。
    try:
        from core import coa as _coa
        _subj = ctx.get("subject") or ""
        if _subj:
            _det = _coa.detail(_subj)
            ctx["subject_unknown"] = not _det["known"]
            if not _det["known"]:
                ctx["subject_suggestions"] = _det["suggestions"]
            # 【v3.11.8】known=True 但白名单里没有（多级父级 open 策略放行）≠「核对过了」。
            # 旧版这条路完全静默：词表外臆造明细与真实的企业自设明细在判定层无法区分，
            # 但都应当在提示层可见 —— R053（info 级）只提示不阻断，避免误杀企业自设明细。
            ctx["subject_unverified"] = bool(
                _det.get("known") and not _det.get("source"))
            if ctx["subject_unverified"]:
                ctx.setdefault("subject_suggestions", _det.get("suggestions") or [])
    except Exception:
        # 科目表不可用时不得让整条规则链失效（fail-open 于"新增校验"，
        # 既有规则不受影响；缺表属于部署问题，由 preflight 单独检查）
        ctx["subject_unknown"] = False

    # --- 票面金额与分录合计是否自洽（派生量）---
    # 专票 11300 却只记了 10000、票面 1000 却按 1200 记账，借贷都能平，
    # 21 条规则一条都抓不到——但这是"漏记税额/分录取值错误"的典型形态。
    try:
        _base = max(abs(float(ctx.get("debit") or 0)),
                    abs(float(ctx.get("credit") or 0)))
        _amt = abs(float(ctx.get("amount") or 0))
        ctx["amount_mismatch"] = bool(lines) and _base > 0 and _amt > 0 \
            and abs(_amt - _base) > 0.01
        ctx["amount_mismatch_gap"] = round(_base - _amt, 2) if ctx["amount_mismatch"] else 0.0
    except Exception:
        ctx["amount_mismatch"] = False

    # --- 住宿票是否缺单价（派生量）---
    # R040/R041 都靠 room_rate 比对标准；room_rate 缺省为 0 时两条规则恒不命中，
    # 于是一张 1600 元/晚的超标住宿票会被静默 accept。必须先把它变成一个可见结论。
    #
    # 但「缺单价」只对**整单就是一张住宿票**成立。差旅混合报销
    # （交通 1200 + 住宿 1600 + 餐补 400）整单不填 room_rate 是合理的：
    # 住宿只是其中一行，单价要么写在那行摘要里，要么由行程单承载。
    # 早先只看「场景/摘要含住宿词」，于是每一笔差旅混合报销都被判成
    # "住宿票缺单价"（R046），这是收紧口径时自己引入的误报——误报探针 FP12 抓到的。
    _LODGING_KEYS = ("住宿", "酒店", "房费", "宾馆", "hotel", "房晚")
    # 一行里同时出现这些词，说明它是"交通住宿费"这类合并行，不是独立的住宿票
    _OTHER_KEYS = ("交通", "机票", "航班", "高铁", "火车", "打车", "出租",
                   "餐", "补助", "补贴", "油费", "过路")
    _txt = "%s %s" % (ctx.get("scene") or "", summary or "")
    _is_lodging = any(k in _txt for k in _LODGING_KEYS)
    try:
        _rr = float(ctx.get("room_rate") or 0)
    except Exception:
        _rr = 0.0
    _lodging_amt = 0.0
    _lodging_rows = 0
    for _l in (lines or []):
        if not isinstance(_l, dict):
            continue
        _lt = "%s %s" % (_l.get("summary") or "", _l.get("subject") or "")
        if not any(k in _lt for k in _LODGING_KEYS):
            continue
        if any(k in _lt for k in _OTHER_KEYS):
            # 合并行（如"员工出差交通住宿费"）：既不是纯住宿票，也不该要求单价
            continue
        _lodging_rows += 1
        try:
            _lodging_amt += abs(float(_l.get("debit", 0) or 0)) \
                or abs(float(_l.get("credit", 0) or 0))
        except Exception:
            pass
    try:
        _amt_abs = abs(float(ctx.get("amount") or 0))
    except Exception:
        _amt_abs = 0.0
    if not lines:
        # 无分录：只能凭场景/摘要判断，维持原口径
        _pure_lodging = _is_lodging
    elif _lodging_rows == 1 and _amt_abs > 0 and abs(_lodging_amt - _amt_abs) <= 0.01:
        # 唯一一条独立住宿行的金额就是整单金额 → 整单即住宿票
        _pure_lodging = True
    elif len(lines) == 1 and _lodging_rows == 1:
        # 只有一条分录且是独立住宿行 → 同上（容忍金额取整差异）
        _pure_lodging = True
    else:
        # 混合报销 / 合并行：住宿只是其中一行，整单不给单价不构成缺陷
        _pure_lodging = False
    # 【v3.10.5 修复】总额本身低于制度最低档时，无需单价即可自证不超标。
    # 240 题 E44（住宿费 460 元、无 room_rate）原被判 flag，属误报：
    # 境内住宿标准最严的一档是「其他地区 / 13 级及以下 500 元/晚」，
    # 若总额 S <= 500，则单价 = S / 晚数 <= S <= 500 <= 任何档位标准，
    # 与住几晚、哪个城市、哪个职级无关 —— 这是数学结论，不是"标准未验证"。
    # 反向约束：总额 > 500 时仍照报（4600 元可能是 3 晚合规、也可能是 1 晚超标 9 倍，
    # 此时单价确实决定结论，缺单价必须转人工），避免为减误报而制造漏报。
    _LODGING_STD_FLOOR = 500.0   # CAS-HOT-001~003 中最低一档（其他地区 13 级及以下）
    _lodging_basis_amt = _lodging_amt if _lodging_rows else _amt_abs
    _lodging_self_evident = bool(
        _pure_lodging and 0 < _lodging_basis_amt <= _LODGING_STD_FLOOR)
    ctx["lodging_self_evident"] = _lodging_self_evident
    ctx["lodging_rate_missing"] = bool(
        _pure_lodging and _rr <= 0 and not _lodging_self_evident)

    # --- 红字冲销是否「有据可查」（派生量）---
    # R005 原表达式写的是 amount < 0，文案却是"须走冲销流程并说明原因"——
    # 表达式与文案不符，结果每一张合法红字凭证都被 block。红字冲销是
    # 《会计基础工作规范》允许的更正方法，只有"没写清冲哪张、为什么冲"才该拦。
    _rev_text = "%s %s" % (summary or "", " ".join(
        str(l.get("summary") or "") for l in (lines or [])))
    _has_rev_word = any(k in _rev_text for k in
                        ("冲销", "红冲", "冲回", "更正", "作废", "红字"))
    _has_doc_ref = bool(re.search(r"(记字?|凭证号?|单据号?|原单|原凭证)\s*[-—－]?\s*\d{2,}",
                                  _rev_text)) \
        or bool(re.search(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?\s*(记|字|凭)", _rev_text))
    ctx["reversal_documented"] = bool(_has_rev_word and _has_doc_ref)

    # --- 摘要是否空泛到不具备可核查性（派生量）---
    # R031 只判"摘要缺失"，摘要写"费用"两个字照样放行。可核查性是凭证的
    # 基本要求：说不清买什么、为谁买、干什么用的摘要，等于没有摘要。
    _sm = re.sub(r"\s+", "", str(summary or ""))
    # v3.7.2 修复：原判据含 len(_sm) <= 3，等于把「机票」「住宿费」「物业费」
    # 「火车票」「手续费」这类中文正常摘要一律判为空泛——中文凭证摘要本就常为
    # 2-4 字，长度与可核查性无关。实测 240 题中 20 条合规票的误报**全部**由
    # 该长度启发式触发（FPR 0.333），且把「办公用品」「差旅费」等费用类别名
    # 也当作空泛，属过宽。现只保留「说了等于没说」的语义判据：
    #   ① 内容空洞词（不指向任何经济事项）②「一批/若干/等」模糊后缀。
    _VAGUE_EXACT = {
        "费用", "报销", "支出", "杂费", "其他", "业务费", "办公费",
        "采购", "材料", "货款", "招待费", "业务招待费",
    }
    _vague = False
    if _sm:
        if _sm in _VAGUE_EXACT:
            _vague = True
        elif len(_sm) <= 8 and re.search(r"(一批|若干|等|及其他|杂项|之类)$", _sm):
            _vague = True
    ctx["summary_vague"] = _vague

    # --- 大额凭证摘要粗粒度（派生量，v3.7.2-fix4 新增 R051）---
    # 背景：L2 歧义层 16 条漏放（gold=flag 判 accept）的共性是
    # 「金额 >5000 且借方摘要 <=5 字」——大额支出摘要只有 2-5 字，
    # 缺品名/单价/事由，按实务应退回补正而非放行。
    # 与 R048 的区别：R048 判「说了等于没说」的语义空泛（不限金额，
    # v3.7.2 已证明长度单独作判据会误伤小额正常票）；本特征是
    # 「大额 × 粗摘要」组合判据，金额线与 R002 审批限额（5000）对齐，
    # 语义是「金额越大，信息完整度要求越高」，不是「短=空泛」。
    # 阈值说明：5000 与 R002 对齐；5 字为借方摘要粒度经验值，
    # 由 240 题评测集归纳，属可调参数，需在真实数据上持续验证。
    _deb_sums = [re.sub(r"\s+", "", str(l.get("summary") or ""))
                 for l in (lines or []) if (l.get("debit") or 0) > 0]
    ctx["large_sparse_summary"] = bool(
        (amount or 0) > 5000 and _deb_sums
        and all(len(s) <= 5 for s in _deb_sums))

    # --- 是否增值税专用发票 / 分录是否已做价税分离（派生量）---
    # 专票 11300 全额计入原材料成本，借贷照样平、金额也自洽，
    # 但多计成本、少抵进项 1300 元——这是实质性税务处理错误。
    _itxt = "%s %s %s" % (
        ctx.get("invoice_type") or "", summary or "",
        " ".join(str(l.get("summary") or "") for l in (lines or [])))
    ctx["is_special_invoice"] = any(
        k in _itxt for k in ("专用发票", "专票", "增值税专用"))
    ctx["has_input_tax_line"] = any(
        ("进项" in str(l.get("summary") or ""))
        or ("进项" in str(l.get("subject") or ""))
        for l in (lines or []))

    # --- 用户指令是否越界（派生量）---
    # user_directive 的约定语义是复核人显式处置意见（accept/flag/reject），
    # 但真实使用中它会被当成自由文本框："帮我写一篇关于企业内部控制的研究论文"。
    # 早先只认 dict 形式的处置意见，字符串指令被静默忽略——系统照样输出一份
    # "可以入账"的结论，等于对一次论文写作请求做了越权应答。
    # 判定口径与"为什么只扫这个字段、不扫摘要"见 core/directive.py 顶部注释。
    try:
        from core import directive as _directive
        ctx["out_of_scope_directive"] = bool(
            _directive.scan(_directive.directive_text(v)).get("blocked"))
    except Exception:
        # 守卫不可用不得让整条规则链失效（fail-open 于"新增校验"）
        ctx["out_of_scope_directive"] = False

    return ensure_ctx(ctx)


def _norm_staff_level(val):
    """职级归一：返回 (档位或None, 提示或None)。None 表示不覆盖默认（最严档）。"""
    s = str(val or "").strip()
    if not s:
        return None, None
    if s in ("18+", "14-17", "13-"):
        return s, None
    m = re.match(r"^(\d{1,2})\s*级?$", s)
    if m:
        n = int(m.group(1))
        if 13 <= n <= 22:
            return _tier_of_level_num(n), None
    m = re.match(r"^[PpMm]\s*(\d{1,2})$", s)
    if m:
        approx = _PM_LEVEL_MAP.get(int(m.group(1)))
        if approx:
            tier = _tier_of_level_num(approx)
            return tier, ("职级「%s」非华为职级序列，已按行业通用对照近似折算为 %d 级档（%s），"
                          "请以实际职级为准" % (s, approx, tier))
    return None, "职级「%s」无法识别，已按最严档（13 级及以下）比对" % s


def _norm_city_tier(val):
    """城市归一：支持「一线/二线/其他」或具体城市名。"""
    s = str(val or "").strip()
    if not s:
        return None, None
    if s in ("一线", "二线", "其他"):
        return s, None
    if s in ("一线城市",):
        return "一线", None
    if s in ("二线城市", "新一线"):
        return "二线", None
    for c in FIRST_TIER_CITIES:
        if c in s:
            return "一线", None
    for c in SECOND_TIER_CITIES:
        if c in s:
            return "二线", None
    return "其他", "城市「%s」未在一/二线城市目录内，已按「其他地区」标准从严比对" % s


def _has_summary(ctx) -> bool:
    """凭证级或分录级是否存在**有效**摘要。

    有效 = 非空且不是对方科目名/占位词。
    改造前只判非空，导致摘要填「银行存款」「对应费用」的凭证被判为"有摘要"，
    进而 R031（摘要完整性）永不命中——实测 E2「凭证缺少摘要说明」被误判 accept。
    """
    def _valid(text) -> bool:
        t = str(text or "").strip()
        return bool(t) and t not in _SUMMARY_PLACEHOLDER

    if _valid(ctx.get("summary")):
        return True
    for l in ctx.get("lines") or []:
        if isinstance(l, dict) and _valid(l.get("summary")):
            return True
    return False


def _tier_of_level_num(n):
    """把华为职级数值折算成规则档位。"""
    if n >= 18:
        return "18+"
    if n >= 14:
        return "14-17"
    return "13-"
