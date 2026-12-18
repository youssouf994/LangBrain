"""
Issue #19: con ACTION il modello sceglie il valore con la riga facoltativa `VALORE:` (`VALUE:`). Senza la riga vale
`valore_attivo` come prima; un valore non ammesso non comanda nulla e sale al padre; la motivazione non conta.
"""

import unittest
from unittest.mock import AsyncMock

from app.agents.dynamic_agent import DynamicAgent
from app.core.configurazione import costruisci_configurazione, imposta_configurazione
from app.tools.effectors import SimulatedEffector

DISPOSITIVI = {"servo": {"valori": ["ON", "OFF"], "valore_attivo": "ON"},
               "ventola": {"valori": ["ON", "OFF"], "valore_attivo": "ON"}}


def agente(risposta: str, targets: list[str], **stati: str):
    tools = {t: SimulatedEffector(t, stati.get(t, "OFF")) for t in targets}
    a = DynamicAgent("organo_banco", targets, tools=tools)
    a.event_log.get_recent_events = AsyncMock(return_value=[])
    a.event_log.log_event = AsyncMock()
    a.ask_brain = AsyncMock(return_value=risposta)
    return a, tools


class ActionValueTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        imposta_configurazione(costruisci_configurazione({"dispositivi": DISPOSITIVI}))
        self.addCleanup(imposta_configurazione, None)

    async def test_action_with_value_off_turns_the_device_off(self):
        a, tools = agente("DECISIONE: ACTION\nMOTIVAZIONE: sotto 28 gradi\nVALORE: OFF", ["servo"], servo="ON")
        risultato = await a.process({"config": {}}, [], [], [])
        self.assertEqual(await tools["servo"].get_tool_value(), "OFF")
        self.assertIn("inviato OFF", risultato["messages"][0].content)

    async def test_action_without_value_sends_the_active_value(self):
        a, tools = agente("DECISIONE: ACTION\nMOTIVAZIONE: caldo", ["servo"])
        await a.process({"config": {}}, [], [], [])
        self.assertEqual(await tools["servo"].get_tool_value(), "ON")

    async def test_already_set_names_the_value(self):
        a, _ = agente("DECISIONE: ACTION\nMOTIVAZIONE: caldo", ["servo"], servo="ON")
        risultato = await a.process({"config": {}}, [], [], [])
        self.assertIn("già impostato a ON", risultato["messages"][0].content)

    async def test_a_value_not_allowed_sends_nothing_and_escalates(self):
        a, tools = agente("DECISIONE: ACTION\nMOTIVAZIONE: -\nVALORE: 50%", ["servo"], servo="ON")
        risultato = await a.process({"config": {}}, [], [], [])
        self.assertEqual(await tools["servo"].get_tool_value(), "ON")
        [esc] = risultato["pending_escalations"]
        self.assertEqual(esc["target_device"], "servo")
        self.assertIn("Comando non ammesso", risultato["messages"][0].content)

    async def test_several_targets_with_different_values(self):
        a, tools = agente("TARGET: servo\nDECISIONE: ACTION\nMOTIVAZIONE: freddo\nVALORE: OFF\n\n"
                          "TARGET: ventola\nDECISIONE: ACTION\nMOTIVAZIONE: caldo\nVALORE: ON",
                          ["servo", "ventola"], servo="ON", ventola="OFF")
        await a.process({"config": {}}, [], [], [])
        self.assertEqual((await tools["servo"].get_tool_value(), await tools["ventola"].get_tool_value()), ("OFF", "ON"))

    async def test_english_answer(self):
        a, tools = agente("**DECISION:** ACTION\n**REASON:** below 28\n**VALUE:** [off]", ["servo"], servo="ON")
        await a.process({"config": {}}, [], [], [])
        self.assertEqual(await tools["servo"].get_tool_value(), "OFF")

    async def test_a_value_written_only_in_the_reason_is_not_used(self):
        a, tools = agente("DECISIONE: ACTION\nMOTIVAZIONE: andrebbe messo VALORE: OFF ma accendo", ["servo"])
        await a.process({"config": {}}, [], [], [])
        self.assertEqual(await tools["servo"].get_tool_value(), "ON")

    async def test_an_escalation_proposes_the_value_of_the_answer(self):
        a, tools = agente("DECISIONE: ESCALATE\nMOTIVAZIONE: chiedo al padre\nVALORE: OFF", ["servo"], servo="ON")
        risultato = await a.process({"config": {}}, [], [], [])
        [esc] = risultato["pending_escalations"]
        self.assertEqual(esc["proposed_action"], "OFF")
        self.assertEqual(await tools["servo"].get_tool_value(), "ON")

    def test_the_contract_describes_the_value_line(self):
        self.assertIn("VALORE:", DynamicAgent("a", ["servo"], tools={}).system_prompt_template)
        self.assertIn("VALORE:", DynamicAgent("b", ["servo", "ventola"], tools={}).system_prompt_template)


if __name__ == "__main__":
    unittest.main()
