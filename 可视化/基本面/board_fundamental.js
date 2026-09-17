/* 基本面 — QMT 公司数据原生表浏览 */

(function () {
    const DEFAULT_TABLES = [
        { key: "Income", label: "利润表" },
        { key: "Balance", label: "资产负债表" },
        { key: "CashFlow", label: "现金流量表" },
        { key: "PershareIndex", label: "主要指标" },
        { key: "Capital", label: "股本结构" },
        { key: "factor_fundamental_valuation", label: "估值指标" },
    ];

    // 按表保留字段语义：CashFlow.net_profit 是净利润，PershareIndex.net_profit 是净利率。
    // 原生字段核对 QMT config 下 shareincome/sharebalance/cashflow/pershare/captial_structure 字典；
    // 估值字段核对 工具/qmt公司数据获取.py 的 build_fundamental_valuation_frame。
    // 静态中文映射仅用于本页，原始 key、数值、排序和数值格式均保留。
    const COMMON_COLUMN_LABELS = {
        "report_date": "报告期",
        "announce_date": "公告日期",
        "period": "季度",
        "name": "证券简称",
        "updated_at": "更新时间",
        "time": "交易日期",
        "htsc_code": "证券代码",
        "table_name": "数据表",
        "m_quarter": "报告季度",
        "m_coverPeriod": "报告覆盖期间",
        "m_currency": "报表币种",
        "m_balanceCurrency": "报表币种",
        "m_industryCode": "行业代码",
        "m_source": "数据来源",
        "m_stateTypeCode": "报表类型代码"
    };

    const TABLE_COLUMN_LABELS = {
        "Income": {
            "m_anntime": "公告日",
            "m_timetag": "报告截止日",
            "revenue_inc": "营业收入",
            "earned_premium": "已赚保费",
            "real_estate_sales_income": "房地产销售收入",
            "total_operating_cost": "营业总成本",
            "real_estate_sales_cost": "房地产销售成本",
            "research_expenses": "研发费用",
            "surrender_value": "退保金",
            "net_payments": "赔付支出净额",
            "net_withdrawal_ins_con_res": "提取保险合同准备金净额",
            "policy_dividend_expenses": "保单红利支出",
            "reinsurance_cost": "分保费用",
            "change_income_fair_value": "公允价值变动收益",
            "futures_loss": "期货损益",
            "trust_income": "托管收益",
            "subsidize_revenue": "补贴收入",
            "other_business_profits": "其他业务利润",
            "net_profit_excl_merged_int_inc": "被合并方在合并前实现净利润",
            "int_inc": "利息收入",
            "handling_chrg_comm_inc": "手续费及佣金收入",
            "less_handling_chrg_comm_exp": "手续费及佣金支出",
            "other_bus_cost": "其他业务成本",
            "plus_net_gain_fx_trans": "汇兑收益",
            "il_net_loss_disp_noncur_asset": "非流动资产处置收益",
            "inc_tax": "所得税",
            "unconfirmed_invest_loss": "未确认投资损失",
            "net_profit_excl_min_int_inc": "归母净利润",
            "less_int_exp": "利息支出",
            "other_bus_inc": "其他业务收入",
            "revenue": "营业总收入",
            "total_expense": "营业成本",
            "less_taxes_surcharges_ops": "营业税金及附加",
            "sale_expense": "销售费用",
            "less_gerl_admin_exp": "管理费用",
            "financial_expense": "财务费用",
            "less_impair_loss_assets": "资产减值损失",
            "plus_net_invest_inc": "投资收益",
            "incl_inc_invest_assoc_jv_entp": "联营企业和合营企业的投资收益",
            "oper_profit": "营业利润",
            "plus_non_oper_rev": "营业外收入",
            "less_non_oper_exp": "营业外支出",
            "tot_profit": "利润总额",
            "net_profit_incl_min_int_inc": "净利润",
            "net_profit_incl_min_int_inc_after": "扣非后净利润",
            "minority_int_inc": "少数股东损益",
            "s_fa_eps_basic": "基本每股收益",
            "s_fa_eps_diluted": "稀释每股收益",
            "total_income": "综合收益总额",
            "total_income_minority": "归属于少数股东的综合收益总额",
            "other_compreh_inc": "其他收益",
            "m_netinterestIncome": "利息净收入",
            "m_netFeesCommissions": "手续费及佣金净收入",
            "m_insuranceBusiness": "保险业务收入",
            "m_separatePremium": "减:分出保费",
            "m_asideReservesUndueLiabilities": "减:提取未到期责任准备金",
            "m_paymentsInsuranceClaims": "赔付支出",
            "m_amortizedCompensationExpenses": "减:摊回赔付支出",
            "m_netReserveInsuranceLiability": "提取保险责任准备金净额",
            "m_policyReserve": "提取保险责任准备金",
            "m_amortizeInsuranceReserve": "减:摊回保险责任准备金",
            "m_nsuranceFeesCommissionExpenses": "保险业务手续费及佣金支出",
            "m_operationAdministrativeExpense": "业务及管理费",
            "m_amortizedReinsuranceExpenditure": "减:摊回分保费用",
            "m_netProfitLossdisposalNonassets": "其中:非流动资产处置净损益",
            "m_otherItemsAffectingNetProfit": "影响净利润的其他项目",
            "operating_revenue": "主营业务收入",
            "cost_of_goods_sold": "主营业务成本",
            "actual_ann_dt": "实际公告日期",
            "net_int_inc": "利息净收入",
            "net_handling_chrg_comm_inc": "手续费及佣金净收入",
            "net_inc_other_ops": "其他经营净收益",
            "oper_exp": "营业支出",
            "plus_net_gain_chg_fv": "公允价值变动净收益",
            "plus_net_inc_other_bus": "其他业务净收益",
            "tot_compreh_inc": "综合收益总额",
            "tot_compreh_inc_min_shrhldr": "归属于少数股东的综合收益总额",
            "tot_compreh_inc_parent_comp": "归属于母公司的综合收益总额"
        },
        "Balance": {
            "m_anntime": "公告日",
            "m_timetag": "报告截止日",
            "internal_shoule_recv": "内部应收款",
            "fixed_capital_clearance": "固定资产清理",
            "should_pay_money": "应付分保账款",
            "settlement_payment": "结算备付金",
            "receivable_premium": "应收保费",
            "accounts_receivable_reinsurance": "应收分保账款",
            "reinsurance_contract_reserve": "应收分保合同准备金",
            "dividends_payable": "应收股利",
            "tax_rebate_for_export": "应收出口退税",
            "subsidies_receivable": "应收补贴款",
            "deposit_receivable": "应收保证金",
            "apportioned_cost": "待摊费用",
            "profit_and_current_assets_with_deal": "待处理流动资产损益",
            "current_assets_one_year": "一年内到期的非流动资产",
            "long_term_receivables": "长期应收款",
            "other_long_term_investments": "其他长期投资",
            "original_value_of_fixed_assets": "固定资产原值",
            "net_value_of_fixed_assets": "固定资产净值",
            "depreciation_reserves_of_fixed_assets": "固定资产减值准备",
            "productive_biological_assets": "生产性生物资产",
            "public_welfare_biological_assets": "公益性生物资产",
            "oil_and_gas_assets": "油气资产",
            "development_expenditure": "开发支出",
            "right_of_split_share_distribution": "股权分置流通权",
            "other_non_mobile_assets": "其他非流动资产",
            "handling_fee_and_commission": "应付手续费及佣金",
            "other_payables": "其他应交款",
            "margin_payable": "应付保证金",
            "internal_accounts_payable": "内部应付款",
            "advance_cost": "预提费用",
            "insurance_contract_reserve": "保险合同准备金",
            "broker_buying_and_selling_securities": "代理买卖证券款",
            "acting_underwriting_securities": "代理承销证券款",
            "international_ticket_settlement": "国际票证结算",
            "domestic_ticket_settlement": "国内票证结算",
            "deferred_income": "递延收益",
            "short_term_bonds_payable": "应付短期债券",
            "long_term_deferred_income": "长期递延收益",
            "undetermined_investment_losses": "未确定的投资损失",
            "quasi_distribution_of_cash_dividends": "拟分配现金股利",
            "provisions_not": "预计负债",
            "cust_bank_dep": "吸收存款及同业存放",
            "provisions": "预计流动负债",
            "less_tsy_stk": "减:库存股",
            "cash_equivalents": "货币资金",
            "loans_to_oth_banks": "拆出资金",
            "tradable_fin_assets": "交易性金融资产",
            "derivative_fin_assets": "衍生金融资产",
            "bill_receivable": "应收票据",
            "account_receivable": "应收账款",
            "advance_payment": "预付账款",
            "int_rcv": "应收利息",
            "other_receivable": "其他应收款",
            "red_monetary_cap_for_sale": "买入返售金融资产",
            "agency_bus_assets": "以公允价值计量且其变动计入当期损益的金融资产",
            "inventories": "存货",
            "other_current_assets": "其他流动资产",
            "total_current_assets": "流动资产合计",
            "loans_and_adv_granted": "发放贷款及垫款",
            "fin_assets_avail_for_sale": "可供出售金融资产",
            "held_to_mty_invest": "持有至到期投资",
            "long_term_eqy_invest": "长期股权投资",
            "invest_real_estate": "投资性房地产",
            "accumulated_depreciation": "累计折旧",
            "fix_assets": "固定资产",
            "constru_in_process": "在建工程",
            "construction_materials": "工程物资",
            "long_term_liabilities": "长期负债",
            "intang_assets": "无形资产",
            "goodwill": "商誉",
            "long_deferred_expense": "长期待摊费用",
            "deferred_tax_assets": "递延所得税资产",
            "total_non_current_assets": "非流动资产合计",
            "tot_assets": "资产总计",
            "shortterm_loan": "短期借款",
            "borrow_central_bank": "向中央银行借款",
            "loans_oth_banks": "拆入资金",
            "tradable_fin_liab": "交易性金融负债",
            "derivative_fin_liab": "衍生金融负债",
            "notes_payable": "应付票据",
            "accounts_payable": "应付账款",
            "advance_peceipts": "预收账款",
            "fund_sales_fin_assets_rp": "卖出回购金融资产款",
            "empl_ben_payable": "应付职工薪酬",
            "taxes_surcharges_payable": "应交税费",
            "int_payable": "应付利息",
            "dividend_payable": "应付股利",
            "other_payable": "其他应付款",
            "non_current_liability_in_one_year": "一年内到期的非流动负债",
            "other_current_liability": "其他流动负债",
            "total_current_liability": "流动负债合计",
            "long_term_loans": "长期借款",
            "bonds_payable": "应付债券",
            "longterm_account_payable": "长期应付款",
            "grants_received": "专项应付款",
            "deferred_tax_liab": "递延所得税负债",
            "other_non_current_liabilities": "其他非流动负债",
            "non_current_liabilities": "非流动负债合计",
            "tot_liab": "负债合计",
            "cap_stk": "实收资本(或股本)",
            "cap_rsrv": "资本公积金",
            "specific_reserves": "专项储备",
            "surplus_rsrv": "盈余公积金",
            "prov_nom_risks": "一般风险准备",
            "undistributed_profit": "未分配利润",
            "cnvd_diff_foreign_curr_stat": "外币报表折算差额",
            "tot_shrhldr_eqy_excl_min_int": "归属于母公司股东权益合计",
            "minority_int": "少数股东权益",
            "total_equity": "所有者权益合计",
            "tot_liab_shrhldr_eqy": "负债和股东权益总计",
            "m_cashAdepositsCentralBank": "现金及存放中央银行款项",
            "m_nobleMetal": "贵金属",
            "m_depositsOtherFinancialInstitutions": "存放同业和其它金融机构款项",
            "m_currentInvestment": "短期投资",
            "m_redemptoryMonetaryCapitalSale": "买入返售金融资产",
            "m_netAmountSubrogation": "应收代位追偿款净额",
            "m_refundableDeposits": "存出保证金",
            "m_netAmountLoanPledged": "保户质押贷款净额",
            "m_fixedTimeDeposit": "定期存款",
            "m_netLongtermDebtInvestments": "长期债权投资净额",
            "m_permanentInvestment": "长期投资",
            "m_depositForcapitalRecognizance": "存出资本保证金",
            "m_netBalConstructionProgress": "在建工程净额",
            "m_separateAccountAssets": "独立账户资产",
            "m_capitalInvicariousBussiness": "代理业务资产",
            "m_otherAssets": "其他资产",
            "m_depositsWithBanksOtherFinancialIns": "其中:同业及其他金融机构存放款项",
            "m_indemnityPayable": "应付赔付款",
            "m_policyDividendPayable": "应付保单红利",
            "m_guaranteeInvestmentFunds": "保户储金及投资款",
            "m_premiumsReceivedAdvance": "预收保费",
            "m_insuranceLiabilities": "保单负债",
            "m_liabilitiesIndependentAccounts": "独立账户负债",
            "m_liabilitiesVicariousBusiness": "代理业务负债",
            "m_otherLiablities": "其他负债",
            "m_capitalPremium": "资本溢价",
            "m_petainedProfit": "保留溢利",
            "m_provisionTransactionRisk": "交易风险准备",
            "m_otherReserves": "其他储备",
            "inventory_depreciation_reserve": "存货跌价准备",
            "current_ratio": "流动比率",
            "agency_bus_liab": "代理业务负债",
            "asset_dep_oth_banks_fin_inst": "存放同业及其他金融机构款项",
            "cash_deposits_central_bank": "现金及存放中央银行款项",
            "liab_dep_oth_banks_fin_inst": "同业及其他金融机构存放款项",
            "oth_assets": "其他资产",
            "oth_liab": "其他负债",
            "precious_metals": "贵金属",
            "rcv_invest": "应收款项类投资",
            "tot_shrhldr_eqy_incl_min_int": "所有者权益合计（含少数股东权益）",
            "total_equity_and_liabilities": "负债和所有者权益总计",
            "unconfirmed_invest_loss": "未确认投资损失"
        },
        "CashFlow": {
            "m_anntime": "公告日",
            "m_timetag": "报告截止日",
            "cash_received_ori_ins_contract_pre": "收到原保险合同保费取得的现金",
            "net_cash_received_rei_ope": "收到再保险业务现金净额",
            "net_increase_insured_funds": "保户储金及投资款净增加额",
            "net_increase_in_disposal": "处置交易性金融资产净增加额",
            "cash_for_interest": "收取利息、手续费及佣金的现金",
            "net_increase_in_repurchase_funds": "回购业务资金净增加额",
            "cash_for_payment_original_insurance": "支付原保险合同赔付款项的现金",
            "cash_payment_policy_dividends": "支付保单红利的现金",
            "disposal_other_business_units": "处置子公司及其他营业单位收到的现金净额",
            "cash_received_from_pledges": "减少质押和定期存款所收到的现金",
            "cash_paid_for_investments": "投资所支付的现金",
            "net_increase_in_pledged_loans": "质押贷款净增加额",
            "cash_paid_by_subsidiaries": "取得子公司及其他营业单位支付的现金净额",
            "increase_in_cash_paid": "增加质押和定期存款所支付的现金",
            "cass_received_sub_abs": "其中",
            "cass_received_sub_investments": "其中:子公司支付给少数股东的股利、利润",
            "minority_shareholder_profit_loss": "少数股东损益",
            "unrecognized_investment_losses": "未确认的投资损失",
            "ncrease_deferred_income": "递延收益增加(减:减少)",
            "projected_liability": "预计负债",
            "increase_operational_payables": "经营性应付项目的增加",
            "reduction_outstanding_amounts_less": "已完工尚未结算款的减少(减:增加)",
            "reduction_outstanding_amounts_more": "已结算尚未完工款的增加(减:减少)",
            "goods_sale_and_service_render_cash": "销售商品、提供劳务收到的现金",
            "net_incr_dep_cob": "客户存款和同业存放款项净增加额",
            "net_incr_loans_central_bank": "向中央银行借款净增加额",
            "net_incr_fund_borr_ofi": "向其他金融机构拆入资金净增加额",
            "tax_levy_refund": "收到的税费返还",
            "cash_paid_invest": "投资支付的现金",
            "other_cash_recp_ral_oper_act": "收到其他与经营活动有关的现金",
            "stot_cash_inflows_oper_act": "经营活动现金流入小计",
            "goods_and_services_cash_paid": "购买商品、接受劳务支付的现金",
            "net_incr_clients_loan_adv": "客户贷款及垫款净增加额",
            "net_incr_dep_cbob": "存放中央银行和同业款项净增加额",
            "handling_chrg_paid": "支付利息、手续费及佣金的现金",
            "cash_pay_beh_empl": "支付给职工以及为职工支付的现金",
            "pay_all_typ_tax": "支付的各项税费",
            "other_cash_pay_ral_oper_act": "支付其他与经营活动有关的现金",
            "stot_cash_outflows_oper_act": "经营活动现金流出小计",
            "net_cash_flows_oper_act": "经营活动产生的现金流量净额",
            "cash_recp_disp_withdrwl_invest": "收回投资所收到的现金",
            "cash_recp_return_invest": "取得投资收益所收到的现金",
            "net_cash_recp_disp_fiolta": "处置固定资产、无形资产和其他长期资产收回的现金净额",
            "other_cash_recp_ral_inv_act": "收到的其他与投资活动有关的现金",
            "stot_cash_inflows_inv_act": "投资活动现金流入小计",
            "cash_pay_acq_const_fiolta": "购建固定资产、无形资产和其他长期资产支付的现金",
            "stot_cash_outflows_inv_act": "投资活动产生的现金流出小计",
            "cash_recp_cap_contrib": "吸收投资收到的现金",
            "cash_recp_borrow": "取得借款收到的现金",
            "proc_issue_bonds": "发行债券收到的现金",
            "other_cash_recp_ral_fnc_act": "收到其他与筹资活动有关的现金",
            "stot_cash_inflows_fnc_act": "筹资活动现金流入小计",
            "cash_prepay_amt_borr": "偿还债务支付现金",
            "cash_pay_dist_dpcp_int_exp": "分配股利、利润或偿付利息支付的现金",
            "other_cash_pay_ral_fnc_act": "支付其他与筹资活动有关的现金",
            "stot_cash_outflows_fnc_act": "筹资活动现金流出小计",
            "net_cash_flows_fnc_act": "筹资活动产生的现金流量净额",
            "eff_fx_flu_cash": "汇率变动对现金的影响",
            "net_incr_cash_cash_equ": "现金及现金等价物净增加额",
            "cash_cash_equ_beg_period": "期初现金及现金等价物余额",
            "cash_cash_equ_end_period": "期末现金及现金等价物余额",
            "net_profit": "净利润",
            "plus_prov_depr_assets": "资产减值准备",
            "depr_fa_coga_dpba": "固定资产折旧、油气资产折耗、生产性生物资产折旧",
            "amort_intang_assets": "无形资产摊销",
            "amort_lt_deferred_exp": "长期待摊费用摊销",
            "decr_deferred_exp": "待摊费用的减少",
            "incr_acc_exp": "预提费用的增加",
            "loss_disp_fiolta": "处置固定资产、无形资产和其他长期资产的损失",
            "loss_scr_fa": "固定资产报废损失",
            "loss_fv_chg": "公允价值变动损失",
            "fin_exp": "财务费用",
            "invest_loss": "投资损失",
            "decr_deferred_inc_tax_assets": "递延所得税资产减少",
            "incr_deferred_inc_tax_liab": "递延所得税负债增加",
            "decr_inventories": "存货的减少",
            "decr_oper_payable": "经营性应收项目的减少",
            "others": "其他",
            "im_net_cash_flows_oper_act": "经营活动现金流量净额（补充资料）",
            "conv_debt_into_cap": "债务转为资本",
            "conv_corp_bonds_due_within_1y": "一年内到期的可转换公司债券",
            "fa_fnc_leases": "融资租入固定资产",
            "end_bal_cash": "现金的期末余额",
            "less_beg_bal_cash": "现金的期初余额",
            "plus_end_bal_cash_equ": "现金等价物的期末余额",
            "less_beg_bal_cash_equ": "现金等价物的期初余额",
            "im_net_incr_cash_cash_equ": "现金及现金等价物净增加额（补充资料）",
            "m_cashSellingProvidingServices": "销售商品、提供劳务收到的现金",
            "m_netDecreaseUnwindingFunds": "拆出资金净减少额",
            "m_netReductionPurchaseRebates": "买入返售款项净减少额",
            "m_netIncreaseDepositsBanks": "存放中央银行和同业款项净增加额",
            "m_netCashReinsuranceBusiness": "支付再保业务现金净额",
            "m_netReductionDeposInveFunds": "保户储金及投资款净减少额",
            "m_netIncreaseUnwindingFunds": "拆出资金净增加额",
            "m_netReductionAmountBorrowedFunds": "拆入资金净减少额",
            "m_netReductionSaleRepurchaseProceeds": "卖出回购款项净减少额",
            "m_investmentPaidInCash": "投资支付的现金",
            "m_paymentOtherCashRelated": "支付其他与投资活动有关的现金",
            "m_cashOutFlowsInvesactivities": "投资活动产生的现金流出小计",
            "m_absorbCashEquityInv": "吸收权益性投资收到的现金",
            "m_otherImpactsOnCash": "其他对现金的影响",
            "m_addOperatingReceivableItems": "经营性应收项目的增加",
            "net_cash_deal_subcompany": "处置子公司及其他收到的现金",
            "fix_intan_other_asset_dispo_cash_payment": "处置固定资产、无形资产和其他长期资产支付的现金净额",
            "cash_from_mino_s_invest_sub": "其中子公司吸收现金",
            "other_cash_pay_ral_inv_act": "支付其他与投资的现金",
            "net_cash_flows_inv_act": "投资活动产生的现金流量净额",
            "net_incr_int_handling_chrg": "收取利息、手续费及佣金的现金"
        },
        "PershareIndex": {
            "s_fa_ocfps": "每股经营活动现金流量",
            "s_fa_bps": "每股净资产",
            "s_fa_eps_basic": "基本每股收益",
            "s_fa_eps_diluted": "稀释每股收益",
            "s_fa_undistributedps": "每股未分配利润",
            "s_fa_surpluscapitalps": "每股资本公积金",
            "adjusted_earnings_per_share": "扣非每股收益",
            "du_return_on_equity": "净资产收益率",
            "sales_gross_profit": "销售毛利率",
            "inc_revenue_rate": "主营收入同比增长",
            "du_profit_rate": "净利润同比增长",
            "inc_net_profit_rate": "归属于母公司所有者的净利润同比增长",
            "adjusted_net_profit_rate": "扣非净利润同比增长",
            "inc_total_revenue_annual": "营业总收入滚动环比增长",
            "inc_net_profit_to_shareholders_annual": "归属净利润滚动环比增长",
            "adjusted_profit_to_profit_annual": "扣非净利润滚动环比增长",
            "equity_roe": "加权净资产收益率",
            "net_roe": "摊薄净资产收益率",
            "total_roe": "摊薄总资产收益率",
            "gross_profit": "毛利率",
            "net_profit": "净利率",
            "actual_tax_rate": "实际税率",
            "pre_pay_operate_income": "预收款/营业收入",
            "sales_cash_flow": "销售现金流/营业收入",
            "gear_ratio": "资产负债比率",
            "inventory_turnover": "存货周转率",
            "m_anntime": "公告日",
            "m_timetag": "报告截止日",
            "inc_revenue": "主营收入",
            "inc_gross_profit": "毛利润",
            "inc_profit_before_tax": "利润总额",
            "du_profit": "净利润",
            "inc_net_profit": "归属于母公司所有者的净利润",
            "adjusted_net_profit": "扣非净利润",
            "s_fa_cfps": "每股现金流量净额",
            "s_fa_ebitps": "每股息税前利润",
            "s_fa_fcfeps": "每股股东自由现金流量",
            "s_fa_fcffps": "每股企业自由现金流量",
            "s_fa_grps": "每股营业总收入",
            "s_fa_orps": "每股营业收入",
            "s_fa_retainedps": "每股留存收益",
            "s_fa_surplusreserveps": "每股盈余公积"
        },
        "Capital": {
            "m_timetag": "报告截止日",
            "m_anntime": "公告日",
            "total_capital": "总股本",
            "circulating_capital": "已上市流通A股",
            "restrict_circulating_capital": "限售流通股份",
            "freeFloatCapital": "自由流通股份"
        },
        "factor_fundamental_valuation": {
            "income_report_date": "利润表报告期",
            "income_announce_date": "利润表公告日期",
            "balance_report_date": "资产负债表报告期",
            "balance_announce_date": "资产负债表公告日期",
            "roe_report_date": "收益率指标报告期",
            "roe_announce_date": "收益率指标公告日期",
            "capital_report_date": "股本报告期",
            "capital_announce_date": "股本公告日期",
            "close": "收盘价",
            "total_capital": "总股本",
            "total_market_val": "总市值",
            "revenue": "营业总收入",
            "revenue_ttm": "营业总收入（滚动十二个月）",
            "net_profit_parent": "归母净利润",
            "net_profit_parent_ttm": "归母净利润（滚动十二个月）",
            "equity_parent": "归母股东权益",
            "pe_ttm": "市盈率（滚动十二个月）",
            "pb": "市净率",
            "roe": "加权净资产收益率",
            "net_roe": "摊薄净资产收益率"
        }
    };

    let activeTable = "Income";
    let tableSpecs = DEFAULT_TABLES.slice();
    let summaryData = null;
    let fetchToken = 0;

    function escapeHtml(text) {
        return String(text ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function apiBaseUrl() {
        try {
            const fromQuery = new URLSearchParams(window.location.search || "").get("apiBase");
            if (fromQuery) {
                return fromQuery.trim().replace(/\/+$/, "");
            }
        } catch (_err) {
            /* ignore */
        }
        try {
            if (typeof resolveApiBaseUrl === "function") {
                return resolveApiBaseUrl();
            }
        } catch (_err) {
            /* ignore */
        }
        return "http://127.0.0.1:8000";
    }

    function formatNumber(value, digits = 2) {
        const num = Number(value);
        if (!Number.isFinite(num)) {
            return "—";
        }
        return num.toLocaleString("zh-CN", {
            minimumFractionDigits: 0,
            maximumFractionDigits: digits,
        });
    }

    function formatValue(value, type) {
        if (value === null || value === undefined || value === "") {
            return "—";
        }
        if (type === "number") {
            return formatNumber(value, 4);
        }
        return escapeHtml(value);
    }

    function isEmptyCell(value) {
        if (value === null || value === undefined || value === "") {
            return true;
        }
        if (typeof value === "number") {
            return !Number.isFinite(value);
        }
        if (typeof value === "string") {
            const normalized = value.trim().toLowerCase();
            return !normalized || normalized === "nan" || normalized === "none" || normalized === "null";
        }
        return false;
    }

    function filterNonEmptyColumns(columns, rows) {
        return columns.filter((column) => rows.some((row) => !isEmptyCell(row[column.key])));
    }

    function formatCompactNumber(value) {
        const num = Number(value);
        if (!Number.isFinite(num)) {
            return "—";
        }
        const abs = Math.abs(num);
        if (abs >= 1e8) {
            return `${formatNumber(num / 1e8, 2)} 亿`;
        }
        if (abs >= 1e4) {
            return `${formatNumber(num / 1e4, 2)} 万`;
        }
        return formatNumber(num, 2);
    }

    async function fetchJson(path) {
        const response = await fetch(`${apiBaseUrl()}${path}`, { cache: "no-store" });
        const payload = await response.json();
        if (!response.ok) {
            const message = payload && payload.error && payload.error.message
                ? payload.error.message
                : `请求失败 (${response.status})`;
            throw new Error(message);
        }
        return payload;
    }

    function renderLoadingState(code) {
        const main = document.getElementById("fundamental-content");
        const side = document.getElementById("right-panel-body");
        if (main) {
            main.innerHTML = `
                <div class="fundamental-head">
                    <h2 class="fundamental-head-title">加载中</h2>
                    <span class="fundamental-head-meta">${escapeHtml(code)}</span>
                </div>
                <p class="fundamental-prose fundamental-state-msg">正在读取 QMT 公司数据…</p>`;
        }
        if (side) {
            side.innerHTML = `<div class="fundamental-side-block"><p class="fundamental-side-prose">加载中…</p></div>`;
        }
    }

    function renderErrorState(code, message) {
        summaryData = null;
        const main = document.getElementById("fundamental-content");
        const side = document.getElementById("right-panel-body");
        if (main) {
            main.innerHTML = `
                <div class="fundamental-head">
                    <h2 class="fundamental-head-title">暂无数据</h2>
                    <span class="fundamental-head-meta">${escapeHtml(code)}</span>
                </div>
                <p class="fundamental-prose fundamental-state-error">${escapeHtml(message)}</p>`;
        }
        if (side) {
            side.innerHTML = `
                <div class="fundamental-side-block">
                    <h3 class="fundamental-side-title">提示</h3>
                    <p class="fundamental-side-prose">${escapeHtml(message)}</p>
                </div>`;
        }
    }

    function renderEmptyState() {
        summaryData = null;
        const main = document.getElementById("fundamental-content");
        const side = document.getElementById("right-panel-body");
        if (main) {
            main.innerHTML = `
                <div class="fundamental-head">
                    <h2 class="fundamental-head-title">基本面</h2>
                    <span class="fundamental-head-meta">请在上方输入股票代码</span>
                </div>
                <p class="fundamental-prose">输入 code 并回车，或从左侧自选股选择，此处将显示 QMT 原生公司数据。</p>`;
        }
        if (side) {
            side.innerHTML = `
                <div class="fundamental-side-block">
                    <h3 class="fundamental-side-title">提示</h3>
                    <p class="fundamental-side-prose">右侧栏显示最新报告期与股本速览。</p>
                </div>`;
        }
    }

    function renderTabs() {
        return `
            <div class="fundamental-tabs" role="tablist">
                ${tableSpecs.map((item) => `
                    <button type="button" class="fundamental-tab ${item.key === activeTable ? "is-active" : ""}"
                        data-table="${escapeHtml(item.key)}" role="tab">
                        ${escapeHtml(tableLabel(item.key, item.label))}
                    </button>`).join("")}
            </div>`;
    }

    function tableLabel(key, fallback) {
        const spec = DEFAULT_TABLES.find((item) => item.key === key);
        return spec ? spec.label : (fallback || key);
    }

    function columnLabel(table, column) {
        const labels = TABLE_COLUMN_LABELS[table] || {};
        return labels[column.key] || COMMON_COLUMN_LABELS[column.key] || column.label || column.key;
    }

    function renderTable(payload) {
        const table = (payload && payload.meta && payload.meta.table) || activeTable;
        const rawColumns = (payload && payload.columns) || [];
        const rows = (payload && payload.rows) || [];
        if (!rawColumns.length || !rows.length) {
            return `<p class="fundamental-state-msg">暂无${escapeHtml(tableLabel(table))}数据。</p>`;
        }
        const columns = filterNonEmptyColumns(rawColumns, rows);
        if (!columns.length) {
            return `<p class="fundamental-state-msg">暂无${escapeHtml(tableLabel(table))}有效字段。</p>`;
        }
        const header = `<tr>${columns.map((column) => `<th data-field="${escapeHtml(column.key)}" class="${column.type === "number" ? "num" : ""}">${escapeHtml(columnLabel(table, column))}</th>`).join("")}</tr>`;
        const body = rows.map((row) => `
            <tr>
                ${columns.map((column) => `<td data-field="${escapeHtml(column.key)}" class="${column.type === "number" ? "num" : ""}">${formatValue(row[column.key], column.type)}</td>`).join("")}
            </tr>`).join("");
        return `
            <div class="fundamental-table-wrap">
                <table class="fundamental-table">
                    <thead>${header}</thead>
                    <tbody>${body}</tbody>
                </table>
            </div>`;
    }

    function renderMainShell(tablePayload) {
        const main = document.getElementById("fundamental-content");
        if (!main) {
            return;
        }
        const meta = (summaryData && summaryData.meta) || {};
        const tableMeta = (tablePayload && tablePayload.meta) || {};
        const title = meta.name || tableMeta.name || meta.code || "—";
        const metaParts = [
            meta.code,
            meta.latest_report ? `最新报告 ${meta.latest_report}` : "",
            tableMeta.table ? `当前表 ${tableLabel(tableMeta.table, tableMeta.label)}` : "",
        ].filter(Boolean).join(" · ");
        main.innerHTML = `
            <div class="fundamental-head">
                <h2 class="fundamental-head-title">${escapeHtml(title)}</h2>
                <span class="fundamental-head-meta">${escapeHtml(metaParts)}</span>
            </div>
            ${renderTabs()}
            <div class="fundamental-tab-panels">
                <div class="fundamental-tab-panel is-active">
                    ${renderTable(tablePayload)}
                </div>
            </div>`;
        bindTabEvents(main);
    }

    function renderSidePanel() {
        const side = document.getElementById("right-panel-body");
        if (!side) {
            return;
        }
        const meta = (summaryData && summaryData.meta) || {};
        const latest = (summaryData && summaryData.latest_by_table) || {};
        const capital = latest.Capital || {};
        side.innerHTML = `
            <div class="fundamental-side-block">
                <h3 class="fundamental-side-title">当前标的</h3>
                <ul class="fundamental-side-list">
                    <li><span>代码</span><span>${escapeHtml(meta.code || "—")}</span></li>
                    <li><span>简称</span><span>${escapeHtml(meta.name || capital.name || "—")}</span></li>
                    <li><span>最新报告</span><span>${escapeHtml(meta.latest_report || "—")}</span></li>
                </ul>
            </div>
            <div class="fundamental-side-block">
                <h3 class="fundamental-side-title">股本速览</h3>
                <ul class="fundamental-side-list">
                    <li><span>报告期</span><span>${escapeHtml(capital.report_date || "—")}</span></li>
                    <li><span>总股本</span><span>${formatCompactNumber(capital.total_capital)}</span></li>
                    <li><span>流通股本</span><span>${formatCompactNumber(capital.circulating_capital)}</span></li>
                    <li><span>自由流通股本</span><span>${formatCompactNumber(capital.freeFloatCapital)}</span></li>
                </ul>
            </div>`;
    }

    function bindTabEvents(main) {
        main.querySelectorAll(".fundamental-tab").forEach((button) => {
            button.addEventListener("click", () => {
                const table = button.getAttribute("data-table") || "Income";
                if (table === activeTable) {
                    return;
                }
                activeTable = table;
                const code = summaryData && summaryData.meta && summaryData.meta.code;
                if (code) {
                    renderCurrentTable(code);
                }
            });
        });
    }

    async function renderCurrentTable(code) {
        const token = ++fetchToken;
        try {
            const payload = await fetchJson(`/api/company/qmt/table?code=${encodeURIComponent(code)}&table=${encodeURIComponent(activeTable)}&limit=12`);
            if (token !== fetchToken) {
                return;
            }
            renderMainShell(payload);
            renderSidePanel();
        } catch (err) {
            if (token !== fetchToken) {
                return;
            }
            renderErrorState(code, err && err.message ? err.message : "QMT 公司数据读取失败");
        }
    }

    async function fetchFundamental(code) {
        const token = ++fetchToken;
        renderLoadingState(code);
        try {
            const [tablesPayload, summaryPayload] = await Promise.all([
                fetchJson("/api/company/qmt/tables"),
                fetchJson(`/api/company/qmt/summary?code=${encodeURIComponent(code)}`),
            ]);
            if (token !== fetchToken) {
                return;
            }
            tableSpecs = Array.isArray(tablesPayload.tables) && tablesPayload.tables.length
                ? tablesPayload.tables
                : DEFAULT_TABLES.slice();
            summaryData = summaryPayload;
            if (!tableSpecs.some((item) => item.key === activeTable)) {
                activeTable = tableSpecs[0].key;
            }
            const tablePayload = await fetchJson(`/api/company/qmt/table?code=${encodeURIComponent(code)}&table=${encodeURIComponent(activeTable)}&limit=12`);
            if (token !== fetchToken) {
                return;
            }
            renderMainShell(tablePayload);
            renderSidePanel();
        } catch (err) {
            if (token !== fetchToken) {
                return;
            }
            renderErrorState(code, err && err.message ? err.message : "QMT 公司数据读取失败");
        }
    }

    function renderFundamental(code) {
        const normalized = String(code || "").trim().toUpperCase();
        if (!normalized) {
            renderEmptyState();
            return Promise.resolve();
        }
        return fetchFundamental(normalized);
    }

    function bootstrapFundamentalPanel() {
        const input = document.getElementById("code-input");
        const code = input ? String(input.value || "").trim().toUpperCase() : "";
        return renderFundamental(code);
    }

    window.ChartBoardView = {
        id: "fundamental",
        label: "基本面",
        init() {
            return bootstrapFundamentalPanel();
        },
        onCodeChange(code) {
            return renderFundamental(code);
        },
    };
})();
