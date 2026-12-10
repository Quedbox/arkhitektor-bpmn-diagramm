"""Explicit expected graphs for the five unmodified user blind inputs.

These builders are test oracles, not a production text interpreter.
"""

from semantic_cases import Case


def actions(c, entries):
    for key, text, actor, line in entries:
        c.action(key, text, actor, c.lines[line])


def invoice():
    roles = ["специалист отдела закупок", "бухгалтер", "руководитель подразделения"]
    c = Case("22", roles, {"специалист": roles[0]})
    a, b, m = roles
    actions(
        c,
        [
            ("receive", "получает счёт", a, 2),
            ("positions", "проверяет указанные позиции", a, 2),
            ("register", "регистрирует документ в системе", a, 2),
            ("send", "передаёт счёт бухгалтеру", a, 3),
            (
                "check",
                "проверяет реквизиты счёта и соответствие суммы условиям закупки",
                b,
                4,
            ),
            ("forward", "передаёт счёт руководителю подразделения", b, 5),
            ("approve", "утверждает счёт", m, 6),
            ("approved", "получает утверждённый счёт", b, 7),
            ("payment", "регистрирует его к оплате", b, 7),
        ],
    )
    c.event("end", "Завершение", c.lines[8])
    c.chain(
        "start",
        "receive",
        "positions",
        "register",
        "send",
        "check",
        "forward",
        "approve",
        "approved",
        "payment",
        "end",
    )
    c.requirement(
        "trigger", "Получение счёта от поставщика", c.lines[1], kind="trigger"
    )
    case, plan, reqs = c.finish()
    plan.start_requirement_ids = [c.ids["trigger"]]
    return case, plan, reqs


def access():
    c = Case(
        "23",
        ["сотрудник", "руководитель подразделения"],
        {"руководитель": "руководитель подразделения"},
    )
    a, m = c.lanes
    actions(
        c,
        [
            (
                "create",
                "создаёт заявку на получение доступа к информационной системе",
                a,
                1,
            ),
            ("level", "указывает необходимый уровень доступа", a, 2),
            ("send", "направляет заявку руководителю", a, 2),
            ("review", "рассматривает заявку", m, 3),
            ("decide", "принимает решение", m, 3),
            ("approve", "утверждает заявку", m, 4),
            ("approved", "получает уведомление об одобрении", a, 4),
            ("reason", "указывает причину отказа", m, 5),
            ("reject", "отклоняет заявку", m, 5),
            ("rejected", "получает уведомление об отказе", a, 5),
        ],
    )
    c.gateway("choice", "exclusiveGateway", c.lines[3])
    c.relation("alternatives", "choice", ["approve", "reason"], c.lines[4])
    c.event("approved_end", "Доступ согласован", c.lines[4])
    c.event("rejected_end", "Доступ отклонён", c.lines[5])
    c.chain("start", "create", "level", "send", "review", "decide", "choice")
    c.edge("choice", "approve", "согласован")
    c.edge("choice", "reason", "не согласован")
    c.chain("approve", "approved", "approved_end")
    c.chain("reason", "reject", "rejected", "rejected_end")
    return c.finish()


def memo():
    c = Case(
        "24",
        ["инициатор документа", "руководитель подразделения"],
        {
            "инициатор": "инициатор документа",
            "руководитель": "руководитель подразделения",
        },
    )
    a, m = c.lanes
    actions(
        c,
        [
            ("prepare", "подготавливает служебную записку", a, 1),
            ("send", "направляет её руководителю", a, 1),
            ("review", "рассматривает служебную записку", m, 2),
            ("comments", "фиксирует замечания", m, 3),
            ("return_doc", "возвращает документ инициатору", m, 3),
            ("receive_comments", "получает замечания", a, 4),
            ("correct", "корректирует служебную записку", a, 4),
            ("resend", "повторно направляет её руководителю", a, 4),
            ("approve", "утверждает служебную записку", m, 8),
            ("receipt", "получает утверждённый документ", a, 9),
            ("save", "сохраняет его в системе", a, 9),
        ],
    )
    c.repeat(
        "repeat_review", "снова рассматривает тот же документ", m, c.lines[5], "review"
    )
    c.repeat(
        "repeat_return",
        "снова возвращается инициатору на доработку",
        None,
        c.lines[6],
        "return_doc",
    )
    c.gateway("choice", "exclusiveGateway", c.lines[3])
    c.relation("loop", "loop", ["review", "correct", "resend"], c.lines[7])
    c.relation("alternatives", "choice", ["comments", "approve"], c.lines[3])
    c.event("end", "Служебная записка утверждена", c.lines[10])
    c.chain("start", "prepare", "send", "review", "choice")
    c.edge("choice", "comments", "есть замечания")
    c.chain("comments", "return_doc", "receive_comments", "correct", "resend", "review")
    c.edge("choice", "approve", "нет замечаний")
    c.chain("approve", "receipt", "save", "end")
    return c.finish()


def onboarding():
    c = Case(
        "25",
        [
            "HR-специалист",
            "ИТ-отдел",
            "служба безопасности",
            "руководитель подразделения",
        ],
        {"руководитель": "руководитель подразделения"},
    )
    h, it, s, m = c.lanes
    actions(
        c,
        [
            ("receive", "получает информацию о выходе нового сотрудника", h, 1),
            ("register", "регистрирует сотрудника", h, 2),
            ("request", "формирует заявку на подготовку рабочего места", h, 2),
            ("account", "создаёт учётную запись сотрудника", it, 4),
            ("computer", "подготавливает компьютер", it, 4),
            ("access", "оформляет необходимые права доступа", s, 5),
            ("systems", "определяет перечень рабочих систем", m, 6),
            ("ready", "проверяет готовность к выходу сотрудника", h, 8),
            ("notify", "уведомляет сотрудника о готовности рабочего места", h, 9),
            ("instructions", "сообщает ему инструкции первого рабочего дня", h, 9),
        ],
    )
    c.gateway("split", "parallelGateway", c.lines[3])
    c.gateway("join", "parallelGateway", c.lines[7])
    c.relation("parallel", "parallel", ["account", "access", "systems"], c.lines[3])
    c.event("end", "Рабочее место подготовлено", c.lines[10])
    c.chain("start", "receive", "register", "request", "split")
    c.chain("split", "account", "computer", "join")
    c.chain("split", "access", "join")
    c.chain("split", "systems", "join")
    c.chain("join", "ready", "notify", "instructions", "end")
    return c.finish()


def contract():
    roles = [
        "инициатор договора",
        "юридический отдел",
        "финансовый отдел",
        "руководитель подразделения",
    ]
    a, legal_actor, f, m = roles
    c = Case("26", roles, {"инициатор": a, "руководитель": m})
    actions(
        c,
        [
            ("receive", "получает проект договора от поставщика", a, 1),
            ("register", "регистрирует проект договора", a, 2),
            ("complete", "проверяет наличие обязательных приложений", a, 2),
            ("send", "направляет комплект документов на согласование", a, 2),
            ("request_docs", "запрашивает недостающие документы у поставщика", a, 3),
            ("update", "обновляет комплект", a, 4),
            ("legal", "анализирует условия договора", legal_actor, 7),
            ("comments", "формирует перечень замечаний", legal_actor, 8),
            ("return_legal", "передаёт его инициатору", legal_actor, 8),
            ("receive_legal", "получает юридические замечания", a, 9),
            ("agree_changes", "согласовывает изменения с поставщиком", a, 9),
            (
                "resend_legal",
                "передаёт обновлённую версию договора юридическому отделу",
                a,
                9,
            ),
            (
                "finance",
                "проверяет стоимость договора, условия оплаты и наличие бюджета",
                f,
                12,
            ),
            (
                "notify_reject",
                "уведомляет инициатора о невозможности согласования договора",
                f,
                13,
            ),
            ("receive_reject", "получает уведомление", a, 14),
            ("close_reject", "закрывает процесс", a, 14),
            ("finance_approve", "согласовывает финансовые условия договора", f, 15),
            ("final", "подготавливает финальную версию договора", a, 17),
            ("send_final", "направляет её руководителю подразделения", a, 17),
            ("manager", "рассматривает финальную версию договора", m, 18),
            ("reason", "указывает причину отказа", m, 19),
            ("return_final", "возвращает договор инициатору", m, 19),
            ("record_reject", "регистрирует отказ", a, 20),
            ("notify_supplier", "уведомляет поставщика", a, 20),
            ("approve", "утверждает договор", m, 21),
            ("approved", "получает утверждённый договор", a, 22),
            ("record", "регистрирует результат согласования", a, 22),
            ("sign", "направляет договор поставщику на подписание", a, 22),
        ],
    )
    c.repeat(
        "repeat_complete", "повторно проверяет его полноту", a, c.lines[4], "complete"
    )
    c.repeat(
        "repeat_legal",
        "повторно выполняет ту же проверку",
        legal_actor,
        c.lines[10],
        "legal",
    )
    for key, kind, line in [
        ("doc_choice", "exclusiveGateway", 3),
        ("split", "parallelGateway", 6),
        ("legal_choice", "exclusiveGateway", 8),
        ("finance_choice", "exclusiveGateway", 13),
        ("join", "parallelGateway", 16),
        ("manager_choice", "exclusiveGateway", 19),
    ]:
        c.gateway(key, kind, c.lines[line])
    c.event(
        "budget_end",
        "Договор отклонён из-за отсутствия бюджета",
        c.lines[14],
        end_mode="terminate",
    )
    c.event("rejected_end", "Договор не согласован", c.lines[20])
    c.event("approved_end", "Договор согласован", c.lines[23])
    c.relation("docs_loop", "loop", ["complete", "request_docs", "update"], c.lines[5])
    c.relation("legal_loop", "loop", ["legal", "comments", "resend_legal"], c.lines[11])
    c.relation("parallel", "parallel", ["legal", "finance"], c.lines[6])
    c.relation("doc_alternatives", "choice", ["request_docs", "send"], c.lines[3])
    c.relation(
        "budget_alternatives",
        "choice",
        ["notify_reject", "finance_approve"],
        c.lines[13],
    )
    c.relation("manager_alternatives", "choice", ["reason", "approve"], c.lines[19])
    c.chain("start", "receive", "register", "complete", "doc_choice")
    c.edge("doc_choice", "request_docs", "неполный")
    c.chain("request_docs", "update", "complete")
    c.edge("doc_choice", "send", "полный")
    c.chain("send", "split")
    c.chain("split", "legal", "legal_choice")
    c.edge("legal_choice", "comments", "есть замечания")
    c.chain(
        "comments",
        "return_legal",
        "receive_legal",
        "agree_changes",
        "resend_legal",
        "legal",
    )
    c.edge("legal_choice", "join", "нет замечаний")
    c.chain("split", "finance", "finance_choice")
    c.edge("finance_choice", "notify_reject", "нет бюджета")
    c.chain("notify_reject", "receive_reject", "close_reject", "budget_end")
    c.edge("finance_choice", "finance_approve", "бюджет имеется")
    c.chain("finance_approve", "join")
    c.chain("join", "final", "send_final", "manager", "manager_choice")
    c.edge("manager_choice", "reason", "отказ")
    c.chain(
        "reason", "return_final", "record_reject", "notify_supplier", "rejected_end"
    )
    c.edge("manager_choice", "approve", "согласие")
    c.chain("approve", "approved", "record", "sign", "approved_end")
    return c.finish()


BUILDERS = [invoice, access, memo, onboarding, contract]
