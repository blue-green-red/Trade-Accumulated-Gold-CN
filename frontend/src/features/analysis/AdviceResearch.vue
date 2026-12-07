<script setup>
import LiveRiskSummary from "../../components/LiveRiskSummary.vue";
import DownsideReview from "../../components/DownsideReview.vue";
import PositionPath from "../../components/PositionPath.vue";
import ParticipationReview from "../../components/ParticipationReview.vue";
import {
  num,
  signed,
  quantity,
  fmtTs,
  priceConditions as symbol,
} from "../../format.js";
defineProps({ advice: Object, partState: String, quoteFresh: Boolean });
const thesisStates = {
  new: "首次判断",
  valid: "原假设成立",
  weakened: "原假设削弱",
  invalidated: "原假设失效",
};
</script>
<template>
  <details class="quiet-details research-details">
    <summary>研究依据、仓位与风险测算</summary>
    <LiveRiskSummary
      :risk="advice.input_account_risk"
      :profile="advice.risk_profile"
      :position="advice.input_position_pct"
      historical
    />
    <div class="live-advice-values">
      <div>
        <div class="l">即时买卖数量</div>
        <div class="v">
          {{
            advice.grams == null
              ? ["buy", "sell"].includes(advice.action)
                ? "数量待确认"
                : "本轮不立即买卖"
              : quantity(advice.grams)
          }}
        </div>
      </div>
      <div>
        <div class="l">建议价格条件</div>
        <div v-if="advice.entry_band" class="v">
          {{ num(advice.entry_band.lower_buy_cny) }}–{{
            num(advice.entry_band.upper_buy_cny)
          }}
          元/克
        </div>
        <div v-else class="v">
          {{ symbol[advice.price_condition] || "价格条件待核对" }}
          {{ advice.price_cny == null ? "" : num(advice.price_cny) + " 元/克" }}
        </div>
        <div v-if="advice.entry_band" class="sub">
          目标费后空间至少
          {{ num(advice.entry_band.min_net_cny_per_gram) }} 元/克
        </div>
      </div>
    </div>
    <div class="live-advice-time">
      <template v-if="advice.trade_horizon_label">
        交易周期 {{ advice.trade_horizon_label }} ·
      </template>
      分析 {{ fmtTs(advice.created_at) }} ·
      <template v-if="advice.expires_at">
        建议有效至 {{ fmtTs(advice.expires_at) }} · 北京时间
      </template>
      <template v-else>随行情和账户变化复评</template>
    </div>
    <div v-if="advice.input_strategy_review" class="live-quote">
      <strong>本轮复核背景</strong>
      <div
        v-if="advice.input_strategy_review.move_since_previous_pct != null"
        class="sub"
      >
        银行报价较上轮输入
        {{ advice.input_strategy_review.move_since_previous_pct > 0 ? "+" : ""
        }}{{ num(advice.input_strategy_review.move_since_previous_pct) }}%
      </div>
      <div class="sub">
        最近{{
          advice.input_strategy_review.lookback_rounds ||
          advice.input_strategy_review.same_plan_rounds
        }}轮中，同一交易方案连续
        {{ advice.input_strategy_review.same_plan_rounds }} 轮，其中
        {{ advice.input_strategy_review.weakened_rounds }} 轮判断削弱或失效。
      </div>
      <div
        v-if="advice.input_strategy_review.revalidate_unchanged_plan"
        class="sub"
      >
        本轮重点复核旧价位，以及新增一笔、维持现仓与减仓的取舍，依据见下方本轮变化和方案比较。
      </div>
    </div>
    <ParticipationReview
      :review="
        advice.participation_review ||
        advice.input_strategy_review?.participation_review
      "
      :snapshot="!advice.participation_review"
    />
    <section
      v-if="advice.reassessment && !advice.presentation"
      class="live-quote live-reassessment"
    >
      <div class="live-section-heading">
        <strong>本轮变化</strong>
        <span class="sub">{{
          thesisStates[advice.reassessment.thesis_status] || "待复核"
        }}</span>
      </div>
      <p class="live-advice-reason">
        {{ advice.reassessment.change_summary }}
      </p>
      <div class="sub">
        <strong>当前假设：</strong>{{ advice.reassessment.thesis }}
      </div>
      <div class="sub">
        <strong>价位依据：</strong>{{ advice.reassessment.price_basis }}
      </div>
    </section>
    <PositionPath
      :path="advice.position_path"
      :steps="advice.presentation?.plan_steps"
      :note="advice.presentation?.execution_note"
      :active="partState === 'current' && quoteFresh"
    />
    <details v-if="advice.exit_comparison?.alternatives" class="live-quote">
      <summary>持有与兑现的费后对比</summary>
      <p class="sub">
        以 {{ num(advice.exit_comparison.reference_sell_cny) }} 元/克兑现，
        分别观察余仓涨至
        {{ num(advice.exit_comparison.continuation_sell_cny) }} 和回落至
        {{ num(advice.exit_comparison.giveback_sell_cny) }} 元/克时的净值变化。
      </p>
      <p
        v-for="(scenario, key) in advice.exit_comparison.alternatives"
        :key="key"
        class="sub"
      >
        {{
          { hold: "继续持有", partial_sale: "部分兑现", full_exit: "全部退出" }[
            key
          ]
        }}
        · 余 {{ quantity(scenario.remaining_grams) }} · 上涨
        {{ signed(scenario.continuation_net_change_cny) }} 元 · 回吐
        {{ signed(scenario.giveback_net_change_cny) }} 元
      </p>
      <p
        v-if="advice.exit_comparison.status === 'limited_by_sellable_grams'"
        class="sub"
      >
        部分出售方案受已确认可卖量限制。
      </p>
    </details>
    <section
      v-if="advice.presentation?.buy_sizing?.length"
      class="live-quote"
      data-buy-sizing
    >
      <div class="live-section-heading">
        <strong>买入克数测算</strong><span class="sub">按分析时数据</span>
      </div>
      <div
        v-for="(size, i) in advice.presentation.buy_sizing"
        :key="i"
        class="sub"
      >
        <strong>{{
          size.retained_order_key
            ? "保留已有买单"
            : {
                immediate: "本轮买入",
                recommend: "限价买入建议",
                needs_review: "回调复评情景",
              }[size.kind]
        }}</strong>
        · 按 {{ num(size.entry_price_cny) }} 元/克
        <template v-if="size.suggested_grams != null">
          · {{ size.retained_order_key ? "待成交" : "建议" }}
          {{ num(size.suggested_grams, 4) }} 克</template
        >
        <div v-if="size.target_add_grams != null">
          达到 {{ num(size.target_position_pct) }}% 总仓位约需追加
          {{ num(size.target_add_grams) }} 克
          <template v-if="size.suggested_grams == null">
            · 克数待复评后确定</template
          >
          <template v-if="size.remaining_after_batch_grams > 0">
            · 本批成交后距目标约
            {{ num(size.remaining_after_batch_grams) }} 克
          </template>
        </div>
        <div
          v-if="
            size.target_fits_cash === false || size.target_fits_risk === false
          "
        >
          按同一价格一次补足目标会超出{{
            size.target_fits_cash === false && size.target_fits_risk === false
              ? "可用现金和风险预算参考"
              : size.target_fits_cash === false
                ? "可用现金"
                : "风险预算参考"
          }}。
        </div>
        <div v-if="size.spending_cny != null">
          {{
            size.retained_order_key
              ? "已有买单占用"
              : size.suggested_grams == null
                ? "按目标估算投入"
                : "按建议估算投入"
          }}
          {{ num(size.spending_cny) }} 元
          <template v-if="size.spending_nav_pct != null">
            · 占净值 {{ num(size.spending_nav_pct) }}%</template
          >
          <template v-if="size.position_after_pct != null">
            · 成交后总仓位 {{ num(size.position_after_pct) }}%</template
          >
        </div>
        <div v-if="size.cash_cap_grams != null || size.risk_cap_grams != null">
          <template v-if="size.cash_cap_grams != null"
            >{{
              size.retained_order_key
                ? "扣其他买单后可支持"
                : "扣现有买单后现金可买"
            }}
            {{ num(size.cash_cap_grams) }} 克</template
          >
          <template
            v-if="size.cash_cap_grams != null && size.risk_cap_grams != null"
          >
            ·
          </template>
          <template v-if="size.risk_cap_grams != null"
            >风险预算上限参考 {{ num(size.risk_cap_grams) }} 克</template
          >
        </div>
        <div v-if="size.account_at_exit_change_cny != null">
          到 {{ num(size.exit_price_cny) }} 元/克时，现仓加本批的扣费净值变化
          {{ signed(size.account_at_exit_change_cny) }} 元（{{
            signed(size.account_at_exit_change_pct, 3)
          }}%）
        </div>
        <template v-if="size.combined_buys">
          <div>
            若本批和其他买单都成交，共买入
            {{ num(size.combined_buys.total_buy_grams) }} 克， 占用
            {{ num(size.combined_buys.total_spending_cny) }} 元
            <template v-if="size.combined_buys.position_after_pct != null">
              · 成交后总仓位 {{ num(size.combined_buys.position_after_pct) }}%
            </template>
            <template v-if="size.combined_buys.remaining_after_batch_grams > 0">
              · 距目标约
              {{ num(size.combined_buys.remaining_after_batch_grams) }} 克
            </template>
            <template v-if="size.combined_buys.cash_covers_all === false">
              · 现金不足以覆盖</template
            >
          </div>
          <div
            v-if="
              size.combined_buys.cash_cap_grams != null &&
              size.combined_buys.cash_cap_grams !== size.cash_cap_grams
            "
          >
            为其他买单留足资金后，本批现金上限
            {{ num(size.combined_buys.cash_cap_grams) }} 克
          </div>
          <div v-if="size.combined_buys.account_at_exit_change_cny != null">
            同一退出价的扣费净值变化
            {{ signed(size.combined_buys.account_at_exit_change_cny) }} 元 （{{
              signed(size.combined_buys.account_at_exit_change_pct, 3)
            }}%）
            <template v-if="size.combined_buys.risk_cap_grams != null">
              · 计入其他买单后，本批风险上限参考
              {{ num(size.combined_buys.risk_cap_grams) }} 克
            </template>
          </div>
        </template>
      </div>
    </section>
    <DownsideReview :items="advice.downside_scenarios" />
    <section class="live-quote" data-advice-basis>
      <strong>关键依据</strong>
      <div
        v-for="(item, index) in advice.presentation?.basis || [
          {
            label: '操作与数量说明',
            text: advice.reason || '本轮未提供判断依据',
          },
        ]"
        :key="index"
      >
        <p class="sub">
          <strong>{{ item.label }}</strong>
        </p>
        <p class="live-advice-reason">{{ item.text }}</p>
      </div>
    </section>
  </details>
</template>
