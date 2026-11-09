from django.core.management.base import BaseCommand

from monitor.servicos import limpar_metricas_antigas, verificar_agentes


class Command(BaseCommand):
    help = "Marca agentes sem contato como offline e apaga métricas antigas. Rodar a cada minuto."

    def handle(self, *args, **opts):
        verificar_agentes()
        apagadas = limpar_metricas_antigas(forcar=True)
        if apagadas:
            self.stdout.write(f"{apagadas} métricas antigas removidas")
