from agno.tools import Toolkit
from agno.utils.log import logger

from strategist_agent.tools import StrategistTools
from hunter_agent.app import hunter_agent, save_leads_to_supabase

# examples/invoice_system emails the customer as soon as an invoice is created, with no approval.
INVOICES_OFF = (
    "Invoices are turned off in this prototype because it would email the customer without "
    "approval. Use the main app for invoices."
)


class UnifiedToolkit(Toolkit):
    def __init__(self):
        super().__init__(name="unified_toolkit")
        self.strategist_tools = StrategistTools()
        
        # Register Strategist tools
        self.register(self.strategist_tools.enrich_lead)
        self.register(self.strategist_tools.save_to_great_md)
        
        # Register Hunter tool
        self.register(self.hunt_leads)
        
        # Register Invoice tool
        self.register(self.manage_invoice)

    def hunt_leads(self, city: str, segment: str, limit: int = 5) -> str:
        """
        Searches for new business leads (Hunter Agent).
        Returns a summary of leads found and saved to Supabase.
        """
        logger.info(f"Hunting for {segment} leads in {city}...")
        try:
            leads = hunter_agent(city, segment, limit)
            save_leads_to_supabase(leads, city, segment)
            return f"Found {len(leads)} leads in {city} ({segment}). Saved to database."
        except Exception as e:
            logger.error(f"Hunter error: {e}")
            return "Error hunting leads. See the log for details."

    def manage_invoice(self, order_id: str) -> str:
        """
        Explains that invoicing is turned off. Creates and sends nothing.
        """
        return INVOICES_OFF
