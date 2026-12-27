/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class AiCreditSystray extends Component {
    static template = "ai_credit_stats.AiCreditSystray";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            open: false,
            budget: 100,
            used: 0,
            remaining: 100,
            percent_used: 0,
            is_low: false,
            recent: [],
            costs: [],
            selectedCostId: "",
        });

        onWillStart(async () => {
            await this.loadStats();
        });
    }

    async loadStats() {
        const data = await this.orm.call("ai.credit.usage", "get_systray_stats", []);
        Object.assign(this.state, data);
        if (!this.state.selectedCostId && data.costs.length) {
            this.state.selectedCostId = String(data.costs[0].id);
        }
    }

    async toggleDropdown() {
        this.state.open = !this.state.open;
        if (this.state.open) {
            await this.loadStats();
        }
    }

    async quickAdd() {
        if (!this.state.selectedCostId) return;
        const data = await this.orm.call(
            "ai.credit.usage",
            "quick_log_usage",
            [parseInt(this.state.selectedCostId, 10)]
        );
        Object.assign(this.state, data);
    }

    openUsageView() {
        this.state.open = false;
        this.action.doAction("ai_credit_stats.action_ai_credit_usage");
    }
}

registry.category("systray").add(
    "ai_credit_stats.AiCreditSystray",
    { Component: AiCreditSystray },
    { sequence: 25 }
);
