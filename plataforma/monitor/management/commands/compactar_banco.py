"""Libera espaço em disco: apaga o histórico além da retenção e compacta o SQLite.

    python manage.py compactar_banco            # retenção do settings (MONITOR_RETENCAO_DIAS)
    python manage.py compactar_banco --dias 1   # guarda só o último dia

O SQLite não devolve ao disco o espaço de linhas apagadas; o VACUUM reescreve o arquivo.
Ele precisa de espaço livre do tamanho do banco já enxuto; com --sem-vacuum só apaga
(o arquivo para de crescer, porque reaproveita o espaço liberado).
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import connection
from django.utils import timezone

from monitor.models import Metrica, MetricaLink


class Command(BaseCommand):
    help = "Apaga métricas antigas e compacta o banco SQLite (VACUUM)."

    def add_arguments(self, parser):
        parser.add_argument("--dias", type=float, help="Dias de histórico a manter")
        parser.add_argument("--sem-vacuum", action="store_true", help="Só apaga, não compacta")

    def handle(self, *args, dias=None, sem_vacuum=False, **opts):
        from django.conf import settings
        dias = settings.MONITOR["RETENCAO_METRICAS_DIAS"] if dias is None else dias
        limite = timezone.now() - timedelta(days=dias)
        for modelo in (Metrica, MetricaLink):
            total = 0
            while True:
                ids = list(modelo.objects.filter(ts__lt=limite).values_list("pk", flat=True)[:20000])
                if not ids:
                    break
                total += modelo.objects.filter(pk__in=ids).delete()[0]
            self.stdout.write(f"{modelo.__name__}: {total} linhas apagadas, {modelo.objects.count()} restantes")
        if connection.vendor == "sqlite" and not sem_vacuum:
            self.stdout.write("Compactando o banco (VACUUM)...")
            with connection.cursor() as c:
                c.execute("VACUUM")
        self.stdout.write("Pronto.")
