"""Curated typed plans, not a text-to-plan implementation or provider fixture."""

import re
from pathlib import Path

from app.bpmn.planning import PlanFlow, PlanNode, ProcessPlan
from app.contracts import Requirement, Requirements

ROOT = Path(__file__).resolve().parents[2]


class Case:
    def __init__(self, name, lanes, aliases=None):
        self.name = name
        self.path = next((ROOT / "examples/inputs").glob(name + "*.txt"))
        self.text = self.path.read_text()
        self.lines = [x for x in self.text.splitlines() if x.strip()]
        self.sources = {
            "description": self.text,
            **{
                f"s{i + 1}": s.strip()
                for i, s in enumerate(re.split(r"(?<=[.!?])\s+|\n+", self.text))
                if s.strip()
            },
        }
        self.lanes, self.aliases = lanes, aliases or {}
        self.items, self.nodes, self.flows, self.ids = [], [], [], {}

    def requirement(
        self, key, text, quote, kind="action", actor=None, refs=(), repeat=None
    ):
        if not any(
            quote in sentence
            for sid, sentence in self.sources.items()
            if sid != "description"
        ):
            candidates = [
                s
                for sid, s in self.sources.items()
                if sid != "description" and s in quote
            ]
            quote = next((s for s in candidates if text.split()[0] in s), candidates[0])
        source_id = next(
            sid
            for sid, sentence in self.sources.items()
            if sid != "description" and quote in sentence
        )
        rid = f"r{len(self.items) + 1}"
        self.items.append(
            Requirement(
                id=rid,
                kind=kind,
                text=text,
                quote=quote,
                source_id=source_id,
                actor=actor,
                refs=[self.ids[x] for x in refs],
                repeat_of=self.ids[repeat] if repeat else None,
            )
        )
        self.ids[key] = rid
        return rid

    def action(self, key, text, actor, quote):
        rid = self.requirement(key, text, quote, actor=actor)
        self.nodes.append(
            PlanNode(
                id=key,
                name=text,
                kind="task",
                actor=self.aliases.get(actor, actor),
                evidence=[quote],
                requirement_ids=[rid],
            )
        )

    def repeat(self, key, text, actor, quote, original):
        rid = self.requirement(key, text, quote, actor=actor, repeat=original)
        next(n for n in self.nodes if n.id == original).requirement_ids.append(rid)

    def event(self, key, text, quote, end_mode="normal"):
        rid = self.requirement(key, text, quote, kind="outcome")
        if end_mode == "terminate":
            self.items[-1].value = "terminate"
        self.nodes.append(
            PlanNode(
                id=key,
                name=text,
                kind="endEvent",
                evidence=[quote],
                requirement_ids=[rid],
                end_mode=end_mode,
            )
        )

    def gateway(self, key, kind, quote):
        self.nodes.append(PlanNode(id=key, name=key, kind=kind, evidence=[quote]))

    def relation(self, key, kind, refs, quote):
        self.requirement(key, kind, quote, kind=kind, refs=refs)

    def chain(self, *keys):
        for a, b in zip(keys, keys[1:]):
            self.edge(a, b)

    def edge(self, a, b, condition=None):
        self.flows.append(
            PlanFlow(source=a, target=b, condition=condition, evidence=self.lines[0])
        )

    def finish(self):
        return (
            self,
            ProcessPlan(
                title=self.name,
                start_event="Начало",
                start_evidence=self.lines[0],
                lanes=self.lanes,
                actor_aliases=self.aliases,
                nodes=self.nodes,
                flows=self.flows,
            ),
            Requirements(process=True, participants=self.lanes, items=self.items),
        )


def participants():
    lanes = ["технический отдел", "финансовый отдел", "руководство"]
    roles = [
        "инженер технического отдела",
        "специалист финансового отдела",
        "руководитель",
    ]
    c = Case("15", lanes, dict(zip(roles, lanes)))
    for key, text, actor, line in [
        ("create", "создаёт заявку", roles[0], 1),
        ("transfer", "передаёт заявку", roles[0], 2),
        ("cost", "проверяет стоимость ремонта", roles[1], 3),
        ("budget", "согласовывает бюджет", roles[1], 3),
        ("prepare", "подготавливает окончательный план ремонта", roles[0], 4),
        ("approve", "утверждает план ремонта", roles[2], 5),
        ("receive", "получает утверждённый план", roles[0], 6),
    ]:
        c.action(key, text, actor, c.lines[line])
    c.event("end", "Завершение", c.lines[6])
    c.chain(
        "start",
        "create",
        "transfer",
        "cost",
        "budget",
        "prepare",
        "approve",
        "receive",
        "end",
    )
    return c.finish()


def complete_xor():
    c = Case("16", ["заявитель", "руководитель"])
    for key, text, actor, quote in [
        ("create", "создаёт заявку", "заявитель", c.lines[1]),
        ("send", "направляет её руководителю", "заявитель", c.lines[1]),
        ("review", "рассматривает заявку", "руководитель", c.lines[2]),
        (
            "approve",
            "утверждает заявку",
            "руководитель",
            "Если заявка одобрена, руководитель утверждает заявку.",
        ),
        (
            "confirm",
            "получает подтверждение",
            "заявитель",
            "Заявитель получает подтверждение.",
        ),
        (
            "register",
            "регистрирует одобренную заявку",
            "заявитель",
            "Заявитель регистрирует одобренную заявку.",
        ),
        (
            "reject",
            "оформляет отказ",
            "руководитель",
            "Если заявка отклонена, руководитель оформляет отказ.",
        ),
        (
            "notify",
            "получает уведомление об отказе",
            "заявитель",
            "Заявитель получает уведомление об отказе.",
        ),
        (
            "reason",
            "сохраняет причину отказа",
            "заявитель",
            "Заявитель сохраняет причину отказа в системе.",
        ),
        ("archive", "архивирует заявку", "заявитель", "Заявитель архивирует заявку."),
    ]:
        c.action(key, text, actor, quote)
    c.event(
        "approved_end",
        "Заявка одобрена",
        "После этого процесс завершается с результатом «Заявка одобрена».",
    )
    c.event(
        "rejected_end",
        "Заявка отклонена",
        "После этого процесс завершается с результатом «Заявка отклонена».",
    )
    c.gateway("choice", "exclusiveGateway", c.lines[3].split(". ")[0] + ".")
    c.relation(
        "alternatives", "choice", ["approve", "reject"], c.lines[3].split(". ")[0] + "."
    )
    c.chain("start", "create", "send", "review", "choice")
    c.edge("choice", "approve", "одобрена")
    c.edge("choice", "reject", "отклонена")
    c.chain("approve", "confirm", "register", "approved_end")
    c.chain("reject", "notify", "reason", "archive", "rejected_end")
    return c.finish()


def three_parallel():
    c = Case("17", ["координатор", "технический отдел", "служба безопасности", "склад"])
    for key, text, actor, line in [
        ("create", "создаёт заявку", "координатор", 1),
        (
            "technical",
            "проверяет техническую готовность оборудования",
            "технический отдел",
            3,
        ),
        ("permission", "оформляет разрешение", "служба безопасности", 4),
        ("reserve", "резервирует необходимые материалы", "склад", 5),
        ("package", "формирует итоговый пакет документов", "координатор", 7),
        ("register", "регистрирует готовность", "координатор", 8),
        ("notify", "уведомляет исполнителей", "координатор", 9),
    ]:
        c.action(key, text, actor, c.lines[line])
    c.event("end", "Завершение", c.lines[10])
    c.gateway("split", "parallelGateway", c.lines[2])
    c.gateway("join", "parallelGateway", c.lines[6])
    c.relation(
        "parallel", "parallel", ["technical", "permission", "reserve"], c.lines[2]
    )
    c.chain("start", "create", "split")
    for key in ["technical", "permission", "reserve"]:
        c.chain("split", key, "join")
    c.chain("join", "package", "register", "notify", "end")
    return c.finish()


def review_loop():
    c = Case("18", ["аналитик", "руководитель"])
    for key, text, actor, line in [
        ("prepare", "подготавливает отчёт", "аналитик", 1),
        ("send", "направляет его руководителю", "аналитик", 1),
        ("review", "проверяет отчёт", "руководитель", 2),
        ("return_report", "возвращает отчёт аналитику", "руководитель", 3),
        ("correct", "исправляет замечания", "аналитик", 4),
        ("resend", "повторно направляет отчёт", "аналитик", 4),
        ("approve", "утверждает отчёт", "руководитель", 7),
        ("receive", "получает утверждённый отчёт", "аналитик", 8),
    ]:
        c.action(key, text, actor, c.lines[line])
    c.repeat(
        "repeat",
        "снова выполняет ту же проверку отчёта",
        "руководитель",
        c.lines[5],
        "review",
    )
    c.event("end", "Завершение", c.lines[8])
    c.gateway("choice", "exclusiveGateway", c.lines[3])
    c.relation("loop", "loop", ["review", "correct", "resend"], c.lines[6])
    c.relation("alternatives", "choice", ["return_report", "approve"], c.lines[3])
    c.chain("start", "prepare", "send", "review", "choice")
    c.edge("choice", "return_report", "есть замечания")
    c.chain("return_report", "correct", "resend", "review")
    c.edge("choice", "approve", "нет замечаний")
    c.chain("approve", "receive", "end")
    return c.finish()


def nested():
    c = Case(
        "19",
        ["координатор работ", "технический отдел", "отдел снабжения"],
        {"координатор": "координатор работ"},
    )
    for key, text, actor, line in [
        ("create", "создаёт заявку", "координатор", 1),
        (
            "diagnose",
            "проводит техническую диагностику оборудования",
            "технический отдел",
            3,
        ),
        ("conclusion", "формирует заключение о его готовности", "технический отдел", 3),
        ("check", "проверяет наличие запасных частей", "отдел снабжения", 4),
        ("reserve_available", "резервирует имеющиеся запчасти", "отдел снабжения", 5),
        ("order_parts", "оформляет заказ поставщику", "отдел снабжения", 6),
        ("receive_parts", "получает недостающие запасные части", "отдел снабжения", 6),
        ("reserve_received", "резервирует полученные запчасти", "отдел снабжения", 6),
        (
            "confirmation",
            "формирует подтверждение готовности оборудования",
            "координатор",
            8,
        ),
        ("register", "регистрирует готовность оборудования", "координатор", 9),
    ]:
        c.action(key, text, actor, c.lines[line])
    c.event("end", "Оборудование подготовлено", c.lines[10])
    for key, kind, line in [
        ("split", "parallelGateway", 2),
        ("choice", "exclusiveGateway", 5),
        ("merge", "exclusiveGateway", 7),
        ("join", "parallelGateway", 7),
    ]:
        c.gateway(key, kind, c.lines[line])
    c.relation("parallel", "parallel", ["diagnose", "check"], c.lines[2])
    c.relation(
        "alternatives", "choice", ["reserve_available", "order_parts"], c.lines[5]
    )
    c.chain("start", "create", "split")
    c.chain("split", "diagnose", "conclusion", "join")
    c.chain("split", "check", "choice")
    c.edge("choice", "reserve_available", "на складе")
    c.chain("reserve_available", "merge")
    c.edge("choice", "order_parts", "недостаточно")
    c.chain(
        "order_parts",
        "receive_parts",
        "reserve_received",
        "merge",
        "join",
        "confirmation",
        "register",
        "end",
    )
    return c.finish()


def sequential():
    c = Case("20", ["оператор", "инженер технического отдела", "руководитель"])
    for key, text, actor, line in [
        ("receive_request", "получает заявку", "оператор", 1),
        ("register_request", "регистрирует её в системе", "оператор", 1),
        (
            "technical",
            "проверяет техническую возможность",
            "инженер технического отдела",
            2,
        ),
        (
            "technical_reject",
            "оформляет технический отказ",
            "инженер технического отдела",
            3,
        ),
        ("transfer_reject", "передаёт его оператору", "инженер технического отдела", 3),
        ("record_technical", "регистрирует технический отказ", "оператор", 4),
        (
            "notify_technical",
            "уведомляет заявителя о техническом отказе",
            "оператор",
            4,
        ),
        ("archive", "архивирует заявку", "оператор", 4),
        (
            "prepare",
            "подготавливает техническое заключение",
            "инженер технического отдела",
            6,
        ),
        (
            "transfer",
            "передаёт заключение руководителю",
            "инженер технического отдела",
            6,
        ),
        ("review", "рассматривает техническое заключение", "руководитель", 7),
        ("decide", "определяет целесообразность выполнения заявки", "руководитель", 7),
        ("manager_reject", "оформляет управленческий отказ", "руководитель", 8),
        ("receive_reject", "получает управленческий отказ", "оператор", 9),
        ("record_manager", "регистрирует управленческий отказ", "оператор", 9),
        (
            "notify_manager",
            "уведомляет заявителя об управленческом отказе",
            "оператор",
            9,
        ),
        ("approve", "утверждает заявку", "руководитель", 11),
        ("receive_approval", "получает утверждение", "оператор", 12),
        ("record_approval", "регистрирует положительное решение", "оператор", 12),
        ("handover", "передаёт заявку исполнителям", "оператор", 12),
    ]:
        c.action(key, text, actor, c.lines[line])
    for key, name, line in [
        ("technical_end", "Технический отказ", 5),
        ("manager_end", "Управленческий отказ", 10),
        ("approved_end", "Заявка принята в работу", 13),
    ]:
        c.event(key, name, c.lines[line])
    c.gateway("first_choice", "exclusiveGateway", c.lines[3])
    c.gateway("second_choice", "exclusiveGateway", c.lines[8])
    c.relation(
        "technical_alternatives", "choice", ["technical_reject", "prepare"], c.lines[3]
    )
    c.relation(
        "manager_alternatives", "choice", ["manager_reject", "approve"], c.lines[8]
    )
    c.chain("start", "receive_request", "register_request", "technical", "first_choice")
    c.edge("first_choice", "technical_reject", "невозможно")
    c.chain(
        "technical_reject",
        "transfer_reject",
        "record_technical",
        "notify_technical",
        "archive",
        "technical_end",
    )
    c.edge("first_choice", "prepare", "возможно")
    c.chain("prepare", "transfer", "review", "decide", "second_choice")
    c.edge("second_choice", "manager_reject", "нецелесообразно")
    c.chain(
        "manager_reject",
        "receive_reject",
        "record_manager",
        "notify_manager",
        "manager_end",
    )
    c.edge("second_choice", "approve", "целесообразно")
    c.chain(
        "approve", "receive_approval", "record_approval", "handover", "approved_end"
    )
    return c.finish()


def design():
    c = Case("21", ["координатор", "дизайнер", "копирайтер", "клиент"])
    for key, text, actor, line in [
        ("brief", "получает бриф", "координатор", 1),
        ("brief_review", "проверяет полноту брифа", "координатор", 1),
        ("request", "запрашивает уточнения", "координатор", 2),
        ("correct_brief", "исправляет бриф", "клиент", 2),
        ("resend_brief", "повторно направляет бриф", "клиент", 2),
        ("visual", "создаёт визуальный макет", "дизайнер", 3),
        ("copy", "пишет текст", "копирайтер", 3),
        ("presentation", "собирает презентацию", "координатор", 4),
        ("send", "направляет презентацию клиенту", "координатор", 4),
        ("client_review", "рассматривает презентацию", "клиент", 5),
        ("comments", "составляет список замечаний", "клиент", 6),
        ("visual_fix", "исправляет макет", "дизайнер", 6),
        ("copy_fix", "исправляет текст", "копирайтер", 6),
        ("revised", "собирает исправленную презентацию", "координатор", 6),
        ("resend", "повторно направляет презентацию клиенту", "координатор", 6),
        ("approve", "утверждает результат", "клиент", 7),
        ("visual_final", "подготавливает финальные графические файлы", "дизайнер", 8),
        ("copy_final", "подготавливает финальные текстовые файлы", "копирайтер", 8),
        ("package", "формирует итоговый пакет", "координатор", 9),
        ("delivery", "передаёт итоговый пакет клиенту", "координатор", 9),
        ("receipt", "получает итоговый пакет", "клиент", 10),
    ]:
        c.action(key, text, actor, c.lines[line])
    c.repeat(
        "brief_repeat",
        "снова выполняет ту же проверку полноты брифа",
        "координатор",
        c.lines[2].split(". ")[-1],
        "brief_review",
    )
    c.repeat(
        "client_repeat",
        "снова выполняет то же рассмотрение презентации",
        "клиент",
        c.lines[6].split(". ")[-1],
        "client_review",
    )
    c.event("end", "Дизайн передан клиенту", c.lines[11])
    for key, kind, line in [
        ("brief_choice", "exclusiveGateway", 2),
        ("client_choice", "exclusiveGateway", 6),
        ("work_split", "parallelGateway", 3),
        ("work_join", "parallelGateway", 4),
        ("fix_split", "parallelGateway", 6),
        ("fix_join", "parallelGateway", 6),
        ("final_split", "parallelGateway", 8),
        ("final_join", "parallelGateway", 9),
    ]:
        c.gateway(
            key,
            kind,
            c.lines[line].split(". ")[0]
            + ("." if not c.lines[line].split(". ")[0].endswith(".") else ""),
        )
    for key, refs, line in [
        ("parallel_work", ["visual", "copy"], 3),
        ("parallel_fix", ["visual_fix", "copy_fix"], 6),
        ("parallel_final", ["visual_final", "copy_final"], 8),
    ]:
        c.relation(
            key,
            "parallel",
            refs,
            c.lines[line].split(". ")[0]
            + ("." if not c.lines[line].split(". ")[0].endswith(".") else ""),
        )
    c.relation(
        "brief_alternatives",
        "choice",
        ["request", "visual"],
        c.lines[2].split(". ")[0] + ".",
    )
    c.relation(
        "client_alternatives",
        "choice",
        ["comments", "approve"],
        c.lines[6].split(". ")[0] + ".",
    )
    c.chain("start", "brief", "brief_review", "brief_choice")
    c.edge("brief_choice", "request", "неполный")
    c.chain("request", "correct_brief", "resend_brief", "brief_review")
    c.edge("brief_choice", "work_split", "полный")
    for key in ["visual", "copy"]:
        c.chain("work_split", key, "work_join")
    c.chain("work_join", "presentation", "send", "client_review", "client_choice")
    c.edge("client_choice", "comments", "нужны изменения")
    c.chain("comments", "fix_split")
    for key in ["visual_fix", "copy_fix"]:
        c.chain("fix_split", key, "fix_join")
    c.chain("fix_join", "revised", "resend", "client_review")
    c.edge("client_choice", "approve", "принято")
    c.chain("approve", "final_split")
    for key in ["visual_final", "copy_final"]:
        c.chain("final_split", key, "final_join")
    c.chain("final_join", "package", "delivery", "receipt", "end")
    return c.finish()


def energy():
    lanes = [
        "диспетчерская служба",
        "техническая служба",
        "отдел охраны труда",
        "руководство электростанции",
    ]
    c = Case("06", lanes, {"диспетчер": lanes[0], "руководитель": lanes[3]})
    for key, text, actor, line in [
        ("initiate", "инициирует подготовку энергоблока", "диспетчер", 1),
        ("send_order", "направляет распоряжение", "диспетчер", 1),
        ("diagnose", "проводит диагностику оборудования", "техническая служба", 3),
        ("conclusion", "формирует заключение", "техническая служба", 3),
        (
            "safety",
            "проверяет выполнение требований безопасности",
            "отдел охраны труда",
            4,
        ),
        ("permission", "оформляет разрешение", "отдел охраны труда", 4),
        ("transfer", "передаёт полученные документы", "диспетчер", 6),
        ("study", "изучает заключение и разрешение", "руководитель", 7),
        ("decision", "принимает решение", "руководитель", 7),
        ("approve", "утверждает запуск", "руководитель", 8),
        ("receive", "получает разрешение", "диспетчер", 8),
        ("start_unit", "выполняет запуск энергоблока", "диспетчер", 8),
        ("register", "регистрирует факт запуска", "диспетчер", 8),
        ("reject", "отклоняет запуск", "руководитель", 9),
        ("ban", "регистрирует запрет", "диспетчер", 9),
        ("notify", "уведомляет техническую службу", "диспетчер", 9),
        ("close", "завершает процесс", "диспетчер", 9),
    ]:
        # Split whole paragraphs into sentence citations where needed.
        sentence = next(
            s
            for sid, s in c.sources.items()
            if sid != "description" and text.split()[0] in s and s in c.lines[line]
        )
        c.action(key, text, actor, sentence)
    c.event("started_end", "Энергоблок запущен", c.lines[8].split(". ")[-1])
    c.event("cancelled_end", "Запуск отменён", c.lines[9])
    for key, kind, line in [
        ("split", "parallelGateway", 2),
        ("join", "parallelGateway", 5),
        ("choice", "exclusiveGateway", 8),
    ]:
        c.gateway(
            key,
            kind,
            c.lines[line].split(". ")[0]
            + ("." if not c.lines[line].split(". ")[0].endswith(".") else ""),
        )
    c.relation("parallel", "parallel", ["diagnose", "safety"], c.lines[2])
    c.relation(
        "alternatives", "choice", ["approve", "reject"], c.lines[8].split(". ")[0] + "."
    )
    c.chain("start", "initiate", "send_order", "split")
    c.chain("split", "diagnose", "conclusion", "join")
    c.chain("split", "safety", "permission", "join")
    c.chain("join", "transfer", "study", "decision", "choice")
    c.edge("choice", "approve", "разрешён")
    c.chain("approve", "receive", "start_unit", "register", "started_end")
    c.edge("choice", "reject", "запрещён")
    c.chain("reject", "ban", "notify", "close", "cancelled_end")
    return c.finish()


BUILDERS = [
    participants,
    complete_xor,
    three_parallel,
    review_loop,
    nested,
    sequential,
    design,
    energy,
]
