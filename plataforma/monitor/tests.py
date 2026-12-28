import base64
import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Agente, Cliente, Equipamento, Licenca, LinkWAN

LINKS_VAZIO = {"links-TOTAL_FORMS": "0", "links-INITIAL_FORMS": "0",
               "links-MIN_NUM_FORMS": "0", "links-MAX_NUM_FORMS": "1000"}


def equip_post(cliente, **extra):
    dados = {"cliente": cliente.pk, "nome": "Câmera", "categoria": "camera", "fabricante": "hikvision",
             "driver": "auto", "ip": "192.168.1.101", "porta_http": "80", "ordem": "0",
             "ativo": "on", "quantidade": "1", "numero_inicial": "1", **LINKS_VAZIO}
    dados.update(extra)
    return dados


class CadastrosTest(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.staff)
        self.cli = Cliente.objects.create(nome="Condomínio Azul", chave="MS-0001")
        self.outro = Cliente.objects.create(nome="Outro", chave="MS-0002")
        Licenca.objects.create(codigo="TESTE", chave="-", clientes=50)

    def test_paginas_abrem(self):
        ag = Agente.objects.create(cliente=self.cli)
        eq = Equipamento.objects.create(cliente=self.cli, nome="GW", categoria="gateway", ip="10.0.0.1")
        for nome, args in [("cad_clientes", []), ("cad_cliente_novo", []), ("cad_cliente", [self.cli.pk]),
                           ("cad_cliente_excluir", [self.cli.pk]), ("cad_agentes", []),
                           ("cad_agente_novo", []), ("cad_agente", [ag.pk]), ("cad_agente_excluir", [ag.pk]),
                           ("cad_equipamento_novo", []),
                           ("cad_equipamento", [eq.pk]), ("cad_equipamento_excluir", [eq.pk]),
                           ("cad_usuarios", []), ("cad_usuario_novo", []), ("cad_usuario", [self.staff.pk])]:
            with self.subTest(nome):
                self.assertEqual(self.client.get(reverse(nome, args=args)).status_code, 200)
        # Os equipamentos ficam dentro do cliente, agrupados por categoria.
        r = self.client.get(reverse("cad_cliente", args=[self.cli.pk]))
        self.assertContains(r, "10.0.0.1")
        self.assertContains(r, "Gateway / roteador")
        self.assertNotContains(self.client.get(reverse("cad_cliente", args=[self.outro.pk])), "10.0.0.1")
        r = self.client.get(reverse("cad_equipamentos") + f"?cliente={self.cli.pk}")
        self.assertRedirects(r, reverse("cad_cliente", args=[self.cli.pk]) + "#equipamentos",
                             fetch_redirect_response=False)

    def test_so_staff(self):
        comum = User.objects.create_user("comum", password="x")
        self.client.force_login(comum)
        self.assertEqual(self.client.get(reverse("cad_clientes")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("cad_clientes")).status_code, 302)

    def test_cliente_criar_editar_excluir(self):
        lista = self.client.get(reverse("cad_clientes"))
        url = reverse("cad_cliente", args=[self.cli.pk])
        self.assertContains(lista, f'data-href="{url}"')
        self.assertContains(lista, f'href="{url}">Condomínio Azul</a>', html=False)
        r = self.client.post(reverse("cad_cliente_novo"), {"chave": "MS-0003", "nome": "Novo", "ativo": "on"})
        novo = Cliente.objects.get(chave="MS-0003")
        self.assertRedirects(r, reverse("cad_cliente", args=[novo.pk]) + "#equipamentos",
                             fetch_redirect_response=False)
        self.assertEqual(novo.agentes.count(), 1)  # cliente novo já nasce com o agente
        self.client.post(reverse("cad_cliente", args=[novo.pk]), {"chave": "MS-0003", "nome": "Novo 2"})
        novo.refresh_from_db()
        self.assertEqual((novo.nome, novo.ativo), ("Novo 2", False))
        r = self.client.post(reverse("cad_cliente_novo"), {"chave": "MS-0003", "nome": "Duplicado"})
        self.assertEqual(r.status_code, 200)  # chave repetida volta com erro
        self.client.post(reverse("cad_cliente_excluir", args=[novo.pk]))
        self.assertFalse(Cliente.objects.filter(pk=novo.pk).exists())

    def test_cliente_gold(self):
        self.client.post(reverse("cad_cliente", args=[self.cli.pk]),
                         {"chave": "MS-0001", "nome": "Condomínio Azul", "gold": "on", "ativo": "on"})
        self.cli.refresh_from_db()
        self.assertTrue(self.cli.gold)
        self.assertContains(self.client.get(reverse("cliente", args=[self.cli.chave])), 'class="medalha"')
        self.assertNotContains(self.client.get(reverse("cliente", args=[self.outro.chave])), 'class="medalha"')
        r = self.client.get(reverse("cliente", args=[self.outro.chave]))
        self.assertContains(r, 'data-staff="true"')
        self.assertContains(r, "Editar cliente")
        self.assertContains(r, "app.css?v=")
        gold = {m["chave"]: m["gold"] for m in self.client.get("/api/dashboard/").json()["mosaico"]}
        self.assertEqual(gold, {"MS-0001": True, "MS-0002": False})

    def test_agente_ini_e_token(self):
        r = self.client.post(reverse("cad_agente_novo"), {"cliente": self.cli.pk, "nome": "Principal",
                                                          "intervalo_segundos": "30",
                                                          "falhas_para_offline": "3", "ativo": "on"})
        ag = Agente.objects.get(cliente=self.cli)
        self.assertRedirects(r, reverse("cad_agente", args=[ag.pk]))
        r = self.client.get(reverse("cad_agente", args=[ag.pk]))
        self.assertContains(r, f"token = {ag.token}")
        self.assertContains(r, "url = http://testserver")
        antigo = ag.token
        self.client.post(reverse("cad_agente_token", args=[ag.pk]))
        ag.refresh_from_db()
        self.assertNotEqual(ag.token, antigo)

    def test_pacote_do_agente(self):
        import io
        import zipfile
        ag = Agente.objects.create(cliente=self.cli)
        r = self.client.get(reverse("cad_agente_pacote", args=[ag.pk]))
        self.assertEqual(r["Content-Type"], "application/zip")
        self.assertIn('filename="e-monitor-agente-ms-0001.zip"', r["Content-Disposition"])
        z = zipfile.ZipFile(io.BytesIO(r.content))
        nomes = set(z.namelist())
        for arquivo in ("instalar.bat", "instalar.ps1", "agente.py", "verificacoes.py",
                        "requirements.txt", "drivers/__init__.py", "agente.ini"):
            self.assertIn(f"e-monitor-agente-ms-0001/{arquivo}", nomes)
        ini = z.read("e-monitor-agente-ms-0001/agente.ini").decode()
        self.assertIn(f"token = {ag.token}\r\n", ini)
        self.assertIn("url = http://testserver\r\n", ini)
        bat = z.read("e-monitor-agente-ms-0001/instalar.bat")
        self.assertNotIn(b"\n", bat.replace(b"\r\n", b""))  # só CRLF
        self.assertTrue(z.read("e-monitor-agente-ms-0001/instalar.ps1").startswith(b"\xef\xbb\xbf"))

    def test_equipamento_senha_cifrada_e_mantida(self):
        self.client.post(reverse("cad_equipamento_novo"), equip_post(self.cli, senha="segredo"))
        eq = Equipamento.objects.get()
        self.assertEqual(eq.senha, "segredo")
        self.assertNotIn("segredo", eq.senha_cifrada)
        self.client.post(reverse("cad_equipamento", args=[eq.pk]), equip_post(self.cli, nome="Cam X"))
        eq.refresh_from_db()
        self.assertEqual((eq.nome, eq.senha), ("Cam X", "segredo"))

    def test_lote_de_cameras(self):
        r = self.client.post(reverse("cad_equipamento_novo"),
                             equip_post(self.cli, nome="Câmera", quantidade="3", senha="s"))
        self.assertRedirects(r, reverse("cad_cliente", args=[self.cli.pk]) + "#equipamentos",
                             fetch_redirect_response=False)
        cams = list(Equipamento.objects.order_by("ip").values_list("nome", "ip"))
        self.assertEqual(cams, [("Câmera 01", "192.168.1.101"), ("Câmera 02", "192.168.1.102"),
                                ("Câmera 03", "192.168.1.103")])
        self.assertTrue(all(e.senha == "s" for e in Equipamento.objects.all()))

    def test_lote_de_outras_categorias(self):
        self.client.post(reverse("cad_equipamento_novo"),
                         equip_post(self.cli, nome="DVR", categoria="gravador", quantidade="2", ip="10.0.0.20"))
        self.assertEqual(list(Equipamento.objects.order_by("nome").values_list("nome", "ip")),
                         [("DVR 01", "10.0.0.20"), ("DVR 02", "10.0.0.21")])
        r = self.client.post(reverse("cad_equipamento_novo"),
                             equip_post(self.cli, nome="GW", categoria="gateway", quantidade="2", ip="10.0.0.1"))
        self.assertContains(r, "Cadastro em lote está disponível para")
        self.assertEqual(Equipamento.objects.count(), 2)

    def test_equipamento_preso_ao_cliente(self):
        meu = Agente.objects.create(cliente=self.cli, nome="Meu")
        Agente.objects.create(cliente=self.outro, nome="Alheio")
        r = self.client.get(reverse("cad_equipamento_novo") + f"?cliente={self.cli.pk}&categoria=gravador")
        self.assertContains(r, f'type="hidden" name="cliente" value="{self.cli.pk}"')
        self.assertContains(r, ">Meu (MS-0001)<")
        self.assertNotContains(r, "Alheio")
        self.assertContains(r, '<option value="gravador" selected>')
        self.assertContains(r, f"Voltar para {self.cli.nome}")
        self.assertEqual(meu.cliente, self.cli)

    def test_duplicar_equipamento(self):
        ag = Agente.objects.create(cliente=self.cli)
        dvr = Equipamento(cliente=self.cli, agente=ag, nome="DVR 1", categoria="gravador", fabricante="hikvision",
                          modelo="DS-7632", ip="10.0.0.11", porta_http=8080, usuario="admin", critico=True)
        dvr.senha = "segredo"
        dvr.save()
        url = reverse("cad_equipamento_novo") + f"?copiar={dvr.pk}"
        r = self.client.get(url)
        self.assertContains(r, "Copiando a configuração de")
        self.assertContains(r, 'value="DS-7632"')
        self.assertContains(r, 'value="8080"')
        self.assertContains(r, f'type="hidden" name="cliente" value="{self.cli.pk}"')
        # Só nome e IP mudam; a senha vem do original.
        self.client.post(url, equip_post(self.cli, nome="DVR 2", ip="10.0.0.12", categoria="gravador",
                                         fabricante="hikvision", modelo="DS-7632", porta_http="8080",
                                         usuario="admin", agente=ag.pk, critico="on"))
        novo = Equipamento.objects.get(nome="DVR 2")
        self.assertEqual((novo.ip, novo.modelo, novo.usuario, novo.senha, novo.critico),
                         ("10.0.0.12", "DS-7632", "admin", "segredo", True))

        gw = Equipamento.objects.create(cliente=self.cli, nome="GW", categoria="gateway", ip="10.0.0.1")
        LinkWAN.objects.create(equipamento=gw, interface="pppoe-out1", nome="Vivo", download_mbps=400)
        r = self.client.get(reverse("cad_equipamento_novo") + f"?copiar={gw.pk}")
        self.assertContains(r, 'name="links-TOTAL_FORMS" value="1"')
        self.assertContains(r, 'value="pppoe-out1"')

    def test_agente_de_outro_cliente_recusado(self):
        ag = Agente.objects.create(cliente=self.outro)
        r = self.client.post(reverse("cad_equipamento_novo"), equip_post(self.cli, agente=ag.pk))
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Equipamento.objects.exists())

    def test_links_do_gateway(self):
        dados = equip_post(self.cli, nome="Router", categoria="gateway", fabricante="mikrotik", ip="10.0.0.1")
        dados.update({"links-TOTAL_FORMS": "1", "links-0-interface": "ether1", "links-0-nome": "Vivo",
                      "links-0-download_mbps": "500"})
        self.client.post(reverse("cad_equipamento_novo"), dados)
        link = LinkWAN.objects.get()
        self.assertEqual((link.interface, link.download_mbps, link.equipamento.nome), ("ether1", 500, "Router"))

    def test_interfaces_do_roteador_sugeridas(self):
        gw = Equipamento.objects.create(cliente=self.cli, nome="GW", categoria="gateway", ip="10.0.0.1",
                                        detalhes={"interfaces": [{"nome": "pppoe-out 1-Vivo", "tipo": "pppoe-out",
                                                                  "running": True, "comentario": ""}]})
        r = self.client.get(reverse("cad_equipamento", args=[gw.pk]))
        self.assertContains(r, 'list="interfaces-roteador"')
        self.assertContains(r, '<option value="pppoe-out 1-Vivo">')

    def test_usuario(self):
        r = self.client.post(reverse("cad_usuario_novo"), {"username": "op", "senha1": "senha-forte-1",
                                                           "senha2": "senha-forte-1", "is_active": "on"})
        self.assertRedirects(r, reverse("cad_usuarios"))
        op = User.objects.get(username="op")
        self.assertTrue(op.check_password("senha-forte-1"))
        self.assertFalse(op.is_staff)
        r = self.client.post(reverse("cad_usuario_novo"), {"username": "x", "senha1": "a1234567",
                                                           "senha2": "b1234567"})
        self.assertFalse(User.objects.filter(username="x").exists())
        # O próprio usuário não consegue tirar o próprio acesso nem se excluir.
        self.client.post(reverse("cad_usuario", args=[self.staff.pk]), {"username": "staff"})
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.is_staff and self.staff.is_active)
        self.client.post(reverse("cad_usuario_excluir", args=[self.staff.pk]))
        self.assertTrue(User.objects.filter(pk=self.staff.pk).exists())


class RelatorioTest(TestCase):
    def test_host_inacessivel_do_agente_antigo_vira_offline(self):
        from .models import Status
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Fazenda", chave="5053")
        ag = Agente.objects.create(cliente=cli)
        cams = [Equipamento.objects.create(cliente=cli, nome=f"C-{n}", categoria="camera", ip=f"192.168.1.{100 + n}")
                for n in (29, 30, 31)]
        # O que o agente 1.0.3 mandava: "respondeu" ao ping (host inacessível), sem tempo de resposta.
        processar_relatorio(ag, {"resultados": [
            {"id": cams[0].pk, "online": True, "latencia_ms": None, "perda_pct": 66.0, "servico_ok": False},
            {"id": cams[1].pk, "online": True, "latencia_ms": None, "perda_pct": 0.0, "servico_ok": False},
            {"id": cams[2].pk, "online": False, "latencia_ms": None, "perda_pct": 100.0},
        ]})
        for c in cams:
            c.refresh_from_db()
        self.assertEqual({c.status for c in cams}, {Status.OFFLINE})
        self.assertEqual({c.perda_pct for c in cams}, {100.0})

    def test_central_de_alarme(self):
        from .models import Evento
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Xapada", chave="4023")
        ag = Agente.objects.create(cliente=cli)
        central = Equipamento.objects.create(cliente=cli, nome="Central 01", categoria="alarme", ip="10.0.1.21",
                                             canais_em_uso=4)

        def relatorio(arming, disparando, zona_estado="normal"):
            processar_relatorio(ag, {"resultados": [{
                "id": central.pk, "online": True, "latencia_ms": 1.0, "perda_pct": 0,
                "detalhes": {
                    "canais": [{"id": str(i), "online": i <= 2} for i in range(1, 33)],
                    "alarme": {"particoes": [{"id": "1", "nome": "Perímetro", "estado": arming,
                                              "disparando": disparando}],
                               "zonas": [{"id": "0", "numero": 1, "nome": "Portão", "particao": "1",
                                          "estado": zona_estado}]}}}]})

        relatorio("desarmada", False)
        relatorio("armada", False)
        relatorio("armada", True, "disparada")
        disparo = Evento.objects.get(tipo=Evento.Tipo.ALARME_DISPARO)
        self.assertIn("zona 1 (Portão)", disparo.detalhe)
        self.assertIsNone(disparo.resolvido_em)
        relatorio("desarmada", False)
        disparo.refresh_from_db()
        self.assertIsNotNone(disparo.resolvido_em)
        estados = list(Evento.objects.filter(tipo=Evento.Tipo.ALARME_ESTADO).order_by("criado_em", "pk")
                       .values_list("titulo", flat=True))
        self.assertEqual(estados, ["Central 01: Perímetro armada", "Central 01: Perímetro desarmada"])
        self.assertFalse(Evento.objects.filter(tipo=Evento.Tipo.ALARME_ESTADO).first().e_problema)
        # Só os 4 canais em uso contam: 2 sem sinal geram evento, os outros 28 não.
        self.assertEqual(Evento.objects.filter(tipo=Evento.Tipo.CANAL_OFFLINE).count(), 2)
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        item = self.client.get(f"/api/cliente/{cli.chave}/").json()["secoes"][0]["itens"][0]
        self.assertEqual(len(item["detalhes"]["canais"]), 4)
        self.assertEqual(item["detalhes"]["alarme"]["particoes"][0]["estado"], "desarmada")

    def test_leitor_facial_e_pabx(self):
        from .models import Evento
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Prédio", chave="7000")
        ag = Agente.objects.create(cliente=cli)
        facial = Equipamento.objects.create(cliente=cli, nome="Facial Hall", categoria="facial", ip="10.0.2.10")
        pabx = Equipamento.objects.create(cliente=cli, nome="CIP 850", categoria="pabx", ip="10.0.2.2")

        def relatorio(violado):
            processar_relatorio(ag, {"resultados": [
                {"id": facial.pk, "online": True, "latencia_ms": 2.0, "perda_pct": 0,
                 "detalhes": {"acesso": {"portas": [{"id": "1", "estado": "fechada"}], "violado": violado}}},
                {"id": pabx.pk, "online": True, "latencia_ms": 1.0, "perda_pct": 0,
                 "detalhes": {"sip": {"responde": True, "porta": 5060, "latencia_ms": 3.0, "servidor": "CIP"}}},
            ]})

        relatorio(False)
        relatorio(True)
        relatorio(True)
        self.assertEqual(Evento.objects.filter(equipamento=facial, referencia="violacao").count(), 1)
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        secoes = {s["chave"]: [i["nome"] for i in s["itens"]]
                  for s in self.client.get(f"/api/cliente/{cli.chave}/").json()["secoes"]}
        self.assertEqual(secoes, {"seguranca": ["Facial Hall"], "comunicacao": ["CIP 850"]})

    def test_olt_eventos(self):
        from .models import Evento
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Condomínio Fibra", chave="8000")
        ag = Agente.objects.create(cliente=cli)
        olt = Equipamento.objects.create(cliente=cli, nome="OLT", categoria="olt", ip="10.0.0.2")

        def onu(i, online=True, rx=-20.0, pon="0/1"):
            return {"id": f"{pon}/{i}", "mac": f"00:00:00:00:00:{i:02d}", "descricao": f"Apto {i}",
                    "online": online, "rx_dbm": rx if online else None, "sinal_fraco": online and rx < -27}

        def relatorio(onus):
            pons = {}
            for o in onus:
                p = pons.setdefault(o["id"].rsplit("/", 1)[0], {"porta": o["id"].rsplit("/", 1)[0], "onus": 0, "online": 0})
                p["onus"] += 1
                p["online"] += o["online"]
            processar_relatorio(ag, {"resultados": [{"id": olt.pk, "online": True, "latencia_ms": 1.0, "perda_pct": 0,
                                                     "detalhes": {"olt": {"onus": onus, "pons": list(pons.values()),
                                                                          "total_onus": len(onus)}}}]})

        base = [onu(i) for i in range(1, 6)] + [onu(1, pon="0/2")]
        relatorio(base)
        # PON 0/1 inteira cai (5 ONUs) e a ONU da 0/2 fica com sinal fraco.
        relatorio([onu(i, online=False) for i in range(1, 6)] + [onu(1, rx=-28.5, pon="0/2")])
        self.assertEqual(Evento.objects.filter(tipo=Evento.Tipo.PON_QUEDA).count(), 1)
        self.assertEqual(Evento.objects.filter(tipo=Evento.Tipo.ONU_OFFLINE).count(), 0)
        self.assertEqual(Evento.objects.get(tipo=Evento.Tipo.ONU_SINAL).referencia, "sinal:0/2/1")
        # Volta tudo; depois só uma ONU cai.
        relatorio(base)
        self.assertFalse(Evento.objects.filter(resolvido_em__isnull=True,
                                               tipo__in=[Evento.Tipo.PON_QUEDA, Evento.Tipo.ONU_SINAL]).exists())
        relatorio([onu(1, online=False)] + base[1:])
        self.assertEqual(Evento.objects.get(tipo=Evento.Tipo.ONU_OFFLINE).titulo, "OLT: ONU 0/1/1 (Apto 1) caiu")

    def test_etiqueta_gold(self):
        Cliente.objects.create(nome="Ouro", chave="9999", gold=True)
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        self.assertContains(self.client.get(reverse("cad_clientes")), 'class="etiqueta etiqueta-gold">GOLD<')

    def test_alfasense_disparos(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import Evento
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Usina", chave="6000")
        ag = Agente.objects.create(cliente=cli, ip_local="10.8.8.20")
        cerca = Equipamento.objects.create(cliente=cli, agente=ag, nome="Fence Smart", categoria="perimetro",
                                           fabricante="alfasense", ip="10.8.8.30")
        url = "/api/agente/eventos/"
        cab = {"HTTP_AUTHORIZATION": f"Token {ag.token}"}

        def disparo(alarme, zona):
            r = self.client.post(url, {"eventos": [{"equipamento_id": cerca.pk, "tipo": "perimetro", "alarme": alarme,
                                                    "zona": zona, "nome_zona": "ZONA-05"}]},
                                 content_type="application/json", **cab)
            self.assertEqual(r.json()["registrados"], 1)

        disparo("intrusion", "01")
        disparo("intrusion", "01")  # repetição na janela: mesmo evento
        disparo("broken_fiber", "02")
        intrusao = Evento.objects.get(tipo=Evento.Tipo.PERIMETRO_INTRUSAO)
        self.assertEqual((intrusao.ocorrencias, intrusao.severidade), (2, "critico"))
        self.assertEqual(intrusao.titulo, "Intrusão no perímetro (intrusão): zona 01 (ZONA-05)")
        self.assertTrue(Evento.objects.filter(tipo=Evento.Tipo.PERIMETRO_FIBRA, referencia="zona:02:fibra").exists())
        cerca.refresh_from_db()
        self.assertEqual(cerca.detalhes["perimetro"]["zonas"]["02"]["alarme"], "fibra rompida")
        # Sem novo disparo por 30 min, a intrusão fecha no próximo relatório; a fibra continua aberta.
        Evento.objects.update(ultima_ocorrencia=timezone.now() - timedelta(minutes=31))
        processar_relatorio(ag, {"resultados": []})
        intrusao.refresh_from_db()
        self.assertIsNotNone(intrusao.resolvido_em)
        self.assertIsNone(Evento.objects.get(tipo=Evento.Tipo.PERIMETRO_FIBRA).resolvido_em)
        # O cadastro mostra a URL para colar na Alfasense, com o IP do PC do agente.
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        self.assertContains(self.client.get(reverse("cad_equipamento", args=[cerca.pk])),
                            "http://10.8.8.20:8780/evento?alarme=intrusion&amp;zona=01")

    def test_alfasense_formato_digifort(self):
        from .models import Evento
        from .servicos import registrar_evento_dispositivo
        cli = Cliente.objects.create(nome="Usina 2", chave="6001")
        cerca = Equipamento.objects.create(cliente=cli, nome="Fence", categoria="perimetro", ip="10.8.8.31")
        registrar_evento_dispositivo(cerca, {"tipo": "perimetro", "alarme": "ALARME-ZONA5", "mensagem": "Alerta-Intrusao"})
        registrar_evento_dispositivo(cerca, {"tipo": "perimetro", "alarme": "QUEBRAFIBRA-ZONA6",
                                             "mensagem": "Alerta-Quebra-de-Fibra"})
        self.assertEqual(Evento.objects.get(tipo=Evento.Tipo.PERIMETRO_INTRUSAO).titulo,
                         "Intrusão no perímetro (intrusão): zona 05")
        self.assertEqual(Evento.objects.get(tipo=Evento.Tipo.PERIMETRO_FIBRA).titulo,
                         "Fibra rompida no perímetro: zona 06")

    def test_alfasense_leitura_de_status(self):
        from .models import Evento
        from .servicos import processar_relatorio
        cli = Cliente.objects.create(nome="Usina 3", chave="6002")
        ag = Agente.objects.create(cliente=cli)
        cerca = Equipamento.objects.create(cliente=cli, nome="Fence", categoria="perimetro", ip="10.8.8.21",
                                           canais_em_uso=4)

        def leitura(fibra_ok=True, sinal_baixo=False):
            processar_relatorio(ag, {"resultados": [{"id": cerca.pk, "online": True, "latencia_ms": 1.0, "perda_pct": 0,
                                                     "detalhes": {"cerca_status": {"1": {
                                                         "nome": "ZONA-01", "fibra_ok": fibra_ok, "laser_ok": True,
                                                         "sinal_dbm": -12.1, "sinal_baixo": sinal_baixo}}}}]})

        leitura()
        leitura(fibra_ok=False, sinal_baixo=True)
        self.assertEqual(sorted(Evento.objects.values_list("titulo", flat=True)),
                         ["Perímetro: fibra com falha na zona 1 (ZONA-01)",
                          "Perímetro: sinal da fibra caiu na zona 1 (ZONA-01)"])
        leitura()
        self.assertFalse(Evento.objects.filter(resolvido_em__isnull=True).exists())
        staff = User.objects.create_user("s", password="x", is_staff=True)
        self.client.force_login(staff)
        item = self.client.get(f"/api/cliente/{cli.chave}/").json()["secoes"][0]["itens"][0]
        self.assertEqual(item["canais_em_uso"], 4)
        self.assertContains(self.client.get(reverse("cad_equipamento", args=[cerca.pk])), "Zonas da cerca")

    def test_contato_gravado_mesmo_se_o_processamento_falhar(self):
        from unittest import mock

        from . import servicos
        cli = Cliente.objects.create(nome="Grande", chave="4024")
        ag = Agente.objects.create(cliente=cli)
        with mock.patch.object(servicos, "_processar_resultados", side_effect=RuntimeError("lento")):
            with self.assertRaises(RuntimeError):
                servicos.processar_relatorio(ag, {"resultados": [], "versao": "1.0.13"})
        ag.refresh_from_db()
        self.assertIsNotNone(ag.ultimo_contato)
        self.assertEqual(ag.versao, "1.0.13")

    def test_metricas_enxutas_e_retencao(self):
        from datetime import timedelta

        from django.utils import timezone

        from . import servicos
        from .models import Metrica
        cli = Cliente.objects.create(nome="Xapada", chave="4100")
        ag = Agente.objects.create(cliente=cli)
        eq = Equipamento.objects.create(cliente=cli, nome="CAM", categoria="camera", ip="10.0.0.5")
        on = {"resultados": [{"id": eq.pk, "online": True, "latencia_ms": 2.0, "perda_pct": 0.0}]}
        off = {"resultados": [{"id": eq.pk, "online": False, "latencia_ms": None, "perda_pct": 100.0}]}
        servicos.processar_relatorio(ag, on)
        servicos.processar_relatorio(ag, on)  # 30 s depois, nada mudou: não grava
        self.assertEqual(Metrica.objects.count(), 1)
        servicos.processar_relatorio(ag, off)  # mudou: grava na hora
        self.assertEqual(Metrica.objects.count(), 2)
        Metrica.objects.update(ts=timezone.now() - timedelta(days=10))
        servicos.processar_relatorio(ag, off)  # sem métrica recente: grava
        self.assertEqual(servicos.limpar_metricas_antigas(forcar=True), 2)
        self.assertEqual(Metrica.objects.count(), 1)


def _par_de_chaves():
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    privada = Ed25519PrivateKey.generate()
    publica = privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return privada, base64.urlsafe_b64encode(publica).decode().rstrip("=")


def _emitir(privada, **dados):
    import base64
    import json
    b = lambda x: base64.urlsafe_b64encode(x).decode().rstrip("=")
    corpo = json.dumps({"v": 1, "id": "L-1", "cli": 1, "emi": "2026-12-01", **dados}).encode()
    return f"MSM1.{b(corpo)}.{b(privada.sign(b'MSM1.' + corpo))}"


class LicencaTest(TestCase):
    def setUp(self):
        from unittest import mock

        from . import licenca
        from .models import conta_principal
        self.privada, publica = _par_de_chaves()
        p = mock.patch.object(licenca, "CHAVE_PUBLICA", publica)
        p.start()
        self.addCleanup(p.stop)
        self.inst = conta_principal().codigo
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.staff)

    def test_demo_limita_clientes_e_equipamentos(self):
        r = self.client.post(reverse("cad_cliente_novo"), {"chave": "A1", "nome": "Primeiro", "ativo": "on"})
        cli = Cliente.objects.get(chave="A1")
        r = self.client.post(reverse("cad_cliente_novo"), {"chave": "A2", "nome": "Segundo", "ativo": "on"})
        self.assertContains(r, "versão de demonstração monitora 1 cliente")
        self.assertFalse(Cliente.objects.filter(chave="A2").exists())
        r = self.client.post(reverse("cad_equipamento_novo"), equip_post(cli, quantidade="4"))
        self.assertContains(r, "até 3 equipamentos")
        self.assertEqual(Equipamento.objects.count(), 0)
        self.client.post(reverse("cad_equipamento_novo"), equip_post(cli, quantidade="3"))
        self.assertEqual(Equipamento.objects.count(), 3)
        r = self.client.post(reverse("cad_equipamento_novo"), equip_post(cli, ip="192.168.1.50"))
        self.assertContains(r, "nenhum disponível")

    def test_ativar_licenca_libera_clientes(self):
        Cliente.objects.create(nome="Primeiro", chave="A1")
        r = self.client.post(reverse("cad_configuracoes"), {
            "acao": "ativar", "chave": _emitir(self.privada, inst=self.inst, cli=2, tit="Empresa X")}, follow=True)
        self.assertContains(r, "Licença L-1 ativada")
        self.assertContains(r, "1 de 2")
        self.client.post(reverse("cad_cliente_novo"), {"chave": "A2", "nome": "Segundo", "ativo": "on"})
        self.assertTrue(Cliente.objects.filter(chave="A2").exists())
        r = self.client.post(reverse("cad_cliente_novo"), {"chave": "A3", "nome": "Terceiro", "ativo": "on"})
        self.assertContains(r, "licenças de cliente estão em uso")
        # Com licença, equipamentos sem limite
        self.client.post(reverse("cad_equipamento_novo"), equip_post(Cliente.objects.get(chave="A1"), quantidade="5"))
        self.assertEqual(Equipamento.objects.count(), 5)

    def test_chaves_recusadas(self):
        from .models import Licenca
        casos = [
            (_emitir(self.privada, inst="OUTR-AINS-TALA"), "emitida para o código OUTR-AINS-TALA"),
            (_emitir(self.privada, inst=self.inst, val="2020-01-01"), "venceu em 01/01/2020"),
            (_emitir(_par_de_chaves()[0], inst=self.inst), "não foi emitida pela MasterSeg"),
            ("qualquer coisa", "Cole a chave inteira"),
        ]
        for chave, erro in casos:
            r = self.client.post(reverse("cad_configuracoes"), {"acao": "ativar", "chave": chave}, follow=True)
            self.assertContains(r, erro)
        self.assertEqual(Licenca.objects.count(), 0)
        boa = _emitir(self.privada, inst=self.inst)
        self.client.post(reverse("cad_configuracoes"), {"acao": "ativar", "chave": boa})
        r = self.client.post(reverse("cad_configuracoes"), {"acao": "ativar", "chave": boa}, follow=True)
        self.assertContains(r, "já foi ativada")

    def test_pagina_mostra_codigo_da_instalacao(self):
        r = self.client.get(reverse("cad_configuracoes"))
        self.assertContains(r, self.inst)
        self.assertContains(r, "Versão de demonstração")


class DesempenhoTest(TestCase):
    def test_resumo_de_24h_no_card(self):
        from datetime import timedelta

        from django.utils import timezone

        from .models import Evento, Metrica
        staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(staff)
        cli = Cliente.objects.create(nome="Rede", chave="R1")
        eq = Equipamento.objects.create(cliente=cli, nome="SW", categoria="switch", ip="10.0.0.2")
        agora = timezone.now()
        for i, (on, lat, perda) in enumerate([(True, 2, 0), (True, 4, 10), (False, None, 100), (True, 6, 0)]):
            Metrica.objects.create(equipamento=eq, ts=agora - timedelta(minutes=i), online=on,
                                   latencia_ms=lat, perda_pct=perda)
        Evento.objects.create(cliente=cli, equipamento=eq, tipo=Evento.Tipo.EQUIP_OFFLINE, titulo="caiu",
                              ocorrencias=2)
        item = self.client.get(f"/api/cliente/{cli.chave}/").json()["secoes"][0]["itens"][0]
        self.assertEqual(item["desempenho"], {"disponibilidade": 75.0, "latencia_media": 4.0, "latencia_max": 6.0,
                                              "perda_media": 3.3, "quedas": 2})


class FeedEFotoTest(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.staff)
        self.cli = Cliente.objects.create(nome="Fazenda", chave="F1")
        self.ag = Agente.objects.create(cliente=self.cli)
        self.cam = Equipamento.objects.create(cliente=self.cli, nome="C-31", categoria="camera", ip="10.0.0.31")

    def test_um_evento_por_equipamento(self):
        from django.utils import timezone

        from .models import Evento
        outra = Equipamento.objects.create(cliente=self.cli, nome="C-23", categoria="camera", ip="10.0.0.23")
        T = Evento.Tipo
        Evento.objects.create(cliente=self.cli, equipamento=self.cam, tipo=T.EQUIP_OFFLINE, titulo="C-31 caiu antes",
                              resolvido_em=timezone.now())
        Evento.objects.create(cliente=self.cli, equipamento=self.cam, tipo=T.EQUIP_ONLINE, titulo="C-31 voltou")
        Evento.objects.create(cliente=self.cli, equipamento=self.cam, tipo=T.EQUIP_OFFLINE, titulo="C-31 intermitente",
                              decisao=Evento.Decisao.CHAMAR_TECNICO)
        Evento.objects.create(cliente=self.cli, equipamento=outra, tipo=T.EQUIP_OFFLINE, titulo="C-23 caiu",
                              resolvido_em=timezone.now())
        Evento.objects.create(cliente=self.cli, equipamento=outra, tipo=T.EQUIP_ONLINE, titulo="C-23 voltou")
        eventos = self.client.get(f"/api/cliente/{self.cli.chave}/").json()["eventos"]
        self.assertEqual([e["titulo"] for e in eventos], ["C-31 intermitente", "C-23 caiu"])
        self.assertTrue(eventos[1]["resolvido"])
        self.assertIsNotNone(eventos[1]["resolvido_em"])

    def test_foto_da_camera(self):
        jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
        url = f"/api/agente/foto/{self.cam.pk}/"
        auth = {"HTTP_AUTHORIZATION": f"Token {self.ag.token}"}
        self.assertEqual(self.client.post(url, b"PNG", content_type="image/jpeg", **auth).status_code, 400)
        self.assertEqual(self.client.post(url, jpeg, content_type="image/jpeg").status_code, 401)
        self.assertEqual(self.client.post(url, jpeg, content_type="image/jpeg", **auth).status_code, 200)
        alheio = Equipamento.objects.create(cliente=Cliente.objects.create(nome="X", chave="X1"), nome="Z",
                                            categoria="camera", ip="1.1.1.1")
        self.assertEqual(self.client.post(f"/api/agente/foto/{alheio.pk}/", jpeg, content_type="image/jpeg",
                                          **auth).status_code, 404)
        item = self.client.get(f"/api/cliente/{self.cli.chave}/").json()["secoes"][0]["itens"][0]
        self.assertIsNotNone(item["foto_em"])
        r = self.client.get(f"/api/equipamento/{self.cam.pk}/foto.jpg")
        self.assertEqual((r.status_code, r["Content-Type"], r.content), (200, "image/jpeg", jpeg))
        self.client.logout()
        self.assertEqual(self.client.get(f"/api/equipamento/{self.cam.pk}/foto.jpg").status_code, 302)


def _assinar_agente(privada, exe, versao):
    import hashlib

    from .atualizacao import MARCADOR_ASSINATURA, mensagem
    sha = hashlib.sha256(exe).hexdigest()
    sig = base64.urlsafe_b64encode(privada.sign(mensagem(versao, sha))).decode().rstrip("=")
    return exe + MARCADOR_ASSINATURA + json.dumps({"versao": versao, "sha256": sha, "assinatura": sig}).encode()


class InstaladorExeTest(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from django.conf import settings

        from . import atualizacao, cadastros
        self.pasta = Path(tempfile.mkdtemp())
        self.privada, publica = _par_de_chaves()
        for alvo, valor in ((cadastros, {"caminho_instalador_exe": lambda: self.pasta / "inst.exe"}),
                            (atualizacao, {"CHAVE_AGENTE_PUBLICA": publica}),
                            (settings, {"MONITOR": {**settings.MONITOR, "DONOS": ["admin"]}})):
            p = mock.patch.multiple(alvo, **valor)
            p.start()
            self.addCleanup(p.stop)
        self.admin = User.objects.create_superuser("admin", password="x")
        self.client.force_login(self.admin)
        self.ag = Agente.objects.create(cliente=Cliente.objects.create(nome="Xapada", chave="XAP-01"))

    def test_envio_e_download_com_configuracao(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from .cadastros import MARCADOR_CONFIG
        url = reverse("cad_agente_pacote", args=[self.ag.pk])
        publicar = reverse("plat_agente")
        self.assertEqual(self.client.get(url)["Content-Type"], "application/zip")  # sem .exe: zip
        r = self.client.post(publicar, {"acao": "publicar", "exe": SimpleUploadedFile("x.exe", b"nada")}, follow=True)
        self.assertContains(r, "não é o instalador")
        exe = b"MZ" + b"\0" * 50
        r = self.client.post(publicar, {"acao": "publicar", "exe": SimpleUploadedFile("i.exe", exe)}, follow=True)
        self.assertContains(r, "não está assinado")
        falsa = _assinar_agente(_par_de_chaves()[0], exe, "1.0.16")
        r = self.client.post(publicar, {"acao": "publicar", "exe": SimpleUploadedFile("i.exe", falsa)}, follow=True)
        self.assertContains(r, "assinatura do instalador não confere")
        r = self.client.post(publicar, {"acao": "publicar", "exe": SimpleUploadedFile(
            "i.exe", _assinar_agente(self.privada, exe, "1.0.16"))}, follow=True)
        self.assertContains(r, "Agente 1.0.16 publicado")
        r = self.client.get(url)
        self.assertIn('filename="E-Monitor-Agente-xap-01.exe"', r["Content-Disposition"])
        corpo = r.content
        self.assertTrue(corpo.startswith(exe + MARCADOR_CONFIG))  # sem a assinatura no meio
        ini = corpo.split(MARCADOR_CONFIG, 1)[1].decode()
        self.assertIn(f"token = {self.ag.token}", ini)
        self.assertIn("url = http://testserver", ini)
        self.assertEqual(self.client.get(url + "?formato=zip")["Content-Type"], "application/zip")
        self.assertContains(self.client.get(reverse("cad_agente", args=[self.ag.pk])), "Baixar instalador (.exe)")

    def test_agente_recebe_a_atualizacao(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from .atualizacao import conferir
        exe = b"MZ" + b"\1" * 80
        self.client.post(reverse("plat_agente"), {"acao": "publicar", "exe": SimpleUploadedFile(
            "i.exe", _assinar_agente(self.privada, exe, "1.0.17"))})
        auth = {"HTTP_AUTHORIZATION": f"Token {self.ag.token}"}
        oferta = lambda v: self.client.post("/api/agente/relatorio/", {"versao": v, "resultados": []},
                                            content_type="application/json", **auth).json()["atualizacao"]
        self.assertIsNone(oferta("1.0.15"))  # não sabe se atualizar: só com o instalador
        self.assertEqual(oferta("1.0.16"), {"versao": "1.0.17", "automatica": True})
        self.assertIsNone(oferta("1.0.17"))
        self.assertEqual(self.client.get("/api/agente/atualizacao/").status_code, 401)
        info = self.client.get("/api/agente/atualizacao/", **auth).json()
        conferir(info["versao"], info["sha256"], info["assinatura"])
        baixado = b"".join(self.client.get(info["url"], **auth).streaming_content)
        self.assertEqual(baixado, exe)
        # Pedido manual: só para quem está desatualizado e sabe se atualizar.
        self.client.post(reverse("plat_agente"), {"acao": "automatica", "ligar": "0"})
        self.assertEqual(oferta("1.0.16"), {"versao": "1.0.17", "automatica": False})
        self.client.post(reverse("plat_agente"), {"acao": "atualizar", "agente": [self.ag.pk]})
        self.ag.refresh_from_db()
        self.assertEqual(self.ag.comando, "atualizar")


class GeradorLicencasTest(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from unittest import mock

        from cryptography.hazmat.primitives import serialization
        from django.conf import settings

        from . import licenca
        privada, publica = _par_de_chaves()
        self.pem = Path(tempfile.mkdtemp()) / "privada.pem"
        self.pem.write_bytes(privada.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
        for alvo, valor in ((licenca, {"CHAVE_PUBLICA": publica}),
                            (settings, {"MONITOR": {**settings.MONITOR, "DONOS": ["dono"],
                                                    "LICENCA_CHAVE_PRIVADA": self.pem}})):
            p = mock.patch.multiple(alvo, **valor)
            p.start()
            self.addCleanup(p.stop)
        self.dono = User.objects.create_user("dono", password="x", is_staff=True, is_superuser=True)
        self.outro_admin = User.objects.create_user("outro", password="x", is_staff=True, is_superuser=True)

    def test_so_o_dono_ve_e_usa(self):
        url = reverse("gerador_licencas")
        self.client.force_login(self.outro_admin)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {"instalacao": "AAAA-BBBB-CCCC", "clientes": "3"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("cad_configuracoes")), reverse("plataforma"))
        self.assertEqual(self.client.get(reverse("plataforma")).status_code, 404)
        self.client.force_login(self.dono)
        self.assertContains(self.client.get(reverse("cad_configuracoes")), reverse("plataforma"))
        self.assertContains(self.client.get(reverse("plataforma")), "Gerar licenças")
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_conta_desta_plataforma_libera_sem_chave_privada(self):
        from . import licenca
        from .models import Conta, LicencaEmitida
        self.pem.unlink()  # como no servidor: sem a chave privada
        self.client.force_login(self.dono)
        for conta in (Conta.objects.create(nome="Revenda Sul"), Conta.objects.get(principal=True)):
            r = self.client.post(reverse("gerador_licencas"), {"instalacao": conta.codigo.lower().replace("-", ""),
                                                               "clientes": "7", "titular": "Empresa X"}, follow=True)
            self.assertContains(r, f"7 clientes liberados na conta {conta.nome}")
            self.assertEqual(licenca.situacao(conta)["clientes_limite"], 7)
            self.assertFalse(licenca.situacao(conta)["demo"])
        self.assertEqual(LicencaEmitida.objects.count(), 0)

    def test_gerar_chave_para_instalacao_de_fora(self):
        from . import licenca
        from .models import LicencaEmitida
        self.client.force_login(self.dono)
        r = self.client.post(reverse("gerador_licencas"), {"instalacao": "zzzz-yyyy-xxxx", "clientes": "7",
                                                           "titular": "Empresa X"})
        lic = LicencaEmitida.objects.get()
        self.assertContains(r, lic.chave)
        dados = licenca.ler_chave(lic.chave)
        self.assertEqual((dados["inst"], dados["cli"], dados["tit"]), ("ZZZZ-YYYY-XXXX", 7, "Empresa X"))

    def test_erros(self):
        from .models import LicencaEmitida
        self.client.force_login(self.dono)
        url = reverse("gerador_licencas")
        self.assertContains(self.client.post(url, {"instalacao": "errado", "clientes": "1"}), "formato XXXX-XXXX-XXXX")
        self.assertContains(self.client.post(url, {"instalacao": "AAAA-BBBB-CCCC", "clientes": "1",
                                                   "validade": "2020-01-01"}), "passado")
        self.pem.unlink()
        self.assertContains(self.client.get(url), "não está neste servidor")
        self.assertEqual(LicencaEmitida.objects.count(), 0)

class ContasTest(TestCase):
    """Cada conta só enxerga o que é dela; o dono vê todas e entra em qualquer uma."""

    def setUp(self):
        from unittest import mock

        from django.conf import settings

        from .models import Conta, PerfilUsuario, conta_principal
        p = mock.patch.object(settings, "MONITOR", {**settings.MONITOR, "DONOS": ["dono"]})
        p.start()
        self.addCleanup(p.stop)
        self.principal = conta_principal()
        self.dono = User.objects.create_user("dono", password="x", is_staff=True, is_superuser=True)
        Licenca.objects.create(conta=self.principal, codigo="P", chave="-", clientes=10)
        self.meu = Cliente.objects.create(nome="Fazenda do dono", chave="MS-1")
        self.revenda = Conta.objects.create(nome="Revenda Sul", mensalidade="150.00", dia_vencimento=10)
        self.usuario_revenda = User.objects.create_user("sul", password="x", is_staff=True)
        PerfilUsuario.objects.create(usuario=self.usuario_revenda, conta=self.revenda)
        self.dele = Cliente.objects.create(nome="Condomínio da revenda", chave="MS-1", conta=self.revenda)
        self.ag_dele = Agente.objects.create(cliente=self.dele)
        self.cam_dele = Equipamento.objects.create(cliente=self.dele, nome="C-01", categoria="camera", ip="10.0.0.1")

    def test_conta_nao_ve_a_outra(self):
        self.client.force_login(self.usuario_revenda)
        mosaico = self.client.get("/api/dashboard/").json()["mosaico"]
        self.assertEqual([m["nome"] for m in mosaico], ["Condomínio da revenda"])
        self.assertEqual([r["nome"] for r in self.client.get("/api/busca/?q=a").json()["resultados"]],
                         ["Condomínio da revenda"])
        # mesma chave nas duas contas: cada um abre o seu
        self.assertEqual(self.client.get("/api/cliente/MS-1/").json()["cliente"]["nome"], "Condomínio da revenda")
        meu_eq = Equipamento.objects.create(cliente=self.meu, nome="GW", categoria="gateway", ip="10.9.9.9")
        meu_ag = Agente.objects.create(cliente=self.meu)
        for url in [reverse("cad_cliente", args=[self.meu.pk]), reverse("cad_equipamento", args=[meu_eq.pk]),
                    reverse("cad_agente", args=[meu_ag.pk]), reverse("cad_agente_pacote", args=[meu_ag.pk]),
                    reverse("cad_usuario", args=[self.dono.pk]), f"/api/equipamento/{meu_eq.pk}/foto.jpg"]:
            self.assertEqual(self.client.get(url).status_code, 404, url)
        self.assertEqual(self.client.post(f"/api/agentes/{meu_ag.pk}/comando/", {"comando": "pausar"}).status_code, 404)
        self.assertNotContains(self.client.get(reverse("cad_clientes")), "Fazenda do dono")
        self.assertNotContains(self.client.get(reverse("cad_usuarios")), ">dono<")
        self.assertEqual([a["cliente"]["nome"] for a in self.client.get("/api/agentes/").json()["agentes"]],
                         ["Condomínio da revenda"])
        self.assertEqual(self.client.get(reverse("plataforma")).status_code, 404)
        # usuário criado pela revenda fica na conta dela
        self.client.post(reverse("cad_usuario_novo"), {"username": "tecnico", "senha1": "Senha-Forte-123",
                                                       "senha2": "Senha-Forte-123", "is_active": "on"})
        self.assertEqual(User.objects.get(username="tecnico").perfil.conta, self.revenda)

    def test_licenca_por_conta_e_suspensao(self):
        self.client.force_login(self.usuario_revenda)
        novo = {"chave": "MS-2", "nome": "Segundo", "ativo": "on"}
        self.assertContains(self.client.post(reverse("cad_cliente_novo"), novo), "demonstração monitora 1 cliente")
        self.client.force_login(self.dono)
        self.client.post(reverse("plat_conta", args=[self.revenda.pk]), {"acao": "liberar", "clientes": "3"})
        self.client.force_login(self.usuario_revenda)
        self.client.post(reverse("cad_cliente_novo"), novo)
        self.assertTrue(Cliente.objects.filter(conta=self.revenda, chave="MS-2").exists())
        r = self.client.post(reverse("cad_cliente_novo"), {**novo, "nome": "Repetido"})
        self.assertContains(r, "Já existe um cliente com esta chave")
        self.revenda.suspensa = True
        self.revenda.save()
        r = self.client.post(reverse("cad_cliente_novo"), {**novo, "chave": "MS-3"})
        self.assertContains(r, "conta está suspensa")
        self.assertContains(self.client.get("/"), "Conta suspensa")

    def test_painel_do_dono(self):
        from datetime import date

        from .models import Conta
        self.client.force_login(self.dono)
        r = self.client.get(reverse("plataforma"))
        self.assertContains(r, "Revenda Sul")
        self.assertContains(r, "Nenhum pagamento registrado")
        self.assertContains(r, "1 de 1")  # clientes da revenda: 1 de 1 (demonstração)
        # pagamento deixa em dia
        self.client.post(reverse("plat_conta", args=[self.revenda.pk]), {
            "acao": "pagamento", "valor": "150,00", "pago_em": "2026-12-20", "referente_ate": "2099-01-10"})
        self.revenda.refresh_from_db()
        self.assertEqual(self.revenda.pago_ate, date(2099, 1, 10))
        self.assertEqual(self.revenda.pagamento[0], "em_dia")
        # instalação pendente: o agente da revenda nunca conectou
        r = self.client.get(reverse("plat_conta", args=[self.revenda.pk]))
        self.assertContains(r, "Agente ainda não instalado")
        # nova conta com administrador e clientes liberados
        r = self.client.post(reverse("plat_conta_nova"), {
            "nome": "Segurança Norte", "usuario": "norte", "senha": "Senha-Forte-123", "clientes": "5"}, follow=True)
        norte = Conta.objects.get(nome="Segurança Norte")
        self.assertEqual(User.objects.get(username="norte").perfil.conta, norte)
        self.assertEqual(norte.licencas.get().clientes, 5)
        # entrar na conta: o dono vê o que a revenda vê, e volta
        self.client.post(reverse("plat_entrar", args=[self.revenda.pk]))
        self.assertEqual([m["nome"] for m in self.client.get("/api/dashboard/").json()["mosaico"]],
                         ["Condomínio da revenda"])
        self.assertContains(self.client.get("/"), "Você está dentro da conta")
        self.assertEqual(self.client.get(reverse("cad_equipamento", args=[self.cam_dele.pk])).status_code, 200)
        self.client.post(reverse("plat_voltar"))
        self.assertEqual([m["nome"] for m in self.client.get("/api/dashboard/").json()["mosaico"]],
                         ["Fazenda do dono"])

    def test_aviso_de_mensalidade(self):
        from datetime import timedelta

        from django.utils import timezone
        self.revenda.pago_ate = timezone.localdate() - timedelta(days=3)
        self.revenda.save()
        self.client.force_login(self.usuario_revenda)
        self.assertContains(self.client.get("/"), "atrasada há 3 dias")
        self.client.force_login(self.dono)
        self.assertNotContains(self.client.get("/"), "atrasada há")


class TelegramTest(TestCase):
    """Configuração do bot em Configurações e avisos dos eventos."""
    TOKEN = "123456789:AAH" + "x" * 32

    def setUp(self):
        from unittest import mock

        from django.conf import settings

        from .models import conta_principal
        p = mock.patch.object(settings, "TRIAGEM", {**settings.TRIAGEM, "MODO": "painel", "ANTHROPIC_API_KEY": ""})
        p.start()
        self.addCleanup(p.stop)
        self.enviadas = []
        self.atualizacoes = []

        self.fotos = []

        def falso_post(url, json=None, timeout=None, data=None, files=None):
            metodo = url.rsplit("/", 1)[1]
            if metodo == "sendPhoto":
                self.fotos.append({**data, "foto": files["photo"][1]})
                resp = mock.Mock(status_code=200)
                resp.json.return_value = {"ok": True, "result": {}}
                return resp
            resp = mock.Mock(status_code=200)
            if metodo == "getMe":
                resp.json.return_value = {"ok": True, "result": {"username": "emonitor_bot"}}
            elif metodo == "getUpdates":
                resp.json.return_value = {"ok": True, "result": self.atualizacoes}
            else:
                self.enviadas.append(json)
                resp.json.return_value = {"ok": True, "result": {}}
            return resp

        p = mock.patch("monitor.telegram.requests.post", side_effect=falso_post)
        p.start()
        self.addCleanup(p.stop)
        self.conta = conta_principal()
        Licenca.objects.create(conta=self.conta, codigo="P", chave="-", clientes=10)
        self.staff = User.objects.create_user("s", password="x", is_staff=True)
        self.cli = Cliente.objects.create(nome="Fazenda <Sul>", chave="MS-9")
        self.ag = Agente.objects.create(cliente=self.cli)

    def _ligar(self):
        self.conta.telegram_token = self.TOKEN
        self.conta.telegram_chat_id = "-100"
        self.conta.telegram_chat_nome = "Equipe"
        self.conta.telegram_ativo = True
        self.conta.save()

    def _relatorio(self, eq, online):
        from .servicos import processar_relatorio
        with self.captureOnCommitCallbacks(execute=True):
            processar_relatorio(self.ag, {"resultados": [
                {"id": eq.pk, "online": online, "latencia_ms": 1.0 if online else None,
                 "perda_pct": 0 if online else 100}]})

    def test_passo_a_passo_em_configuracoes(self):
        self.client.force_login(self.staff)
        url = reverse("cad_configuracoes")
        r = self.client.post(url, {"acao": "telegram_token", "token": "errado"}, follow=True)
        self.assertContains(r, "Token inválido")
        self.client.post(url, {"acao": "telegram_token", "token": self.TOKEN})
        self.conta.refresh_from_db()
        self.assertEqual(self.conta.telegram_bot, "emonitor_bot")
        self.assertEqual(self.conta.telegram_token, self.TOKEN)
        self.assertNotIn(self.TOKEN, self.conta.telegram_token_cifrado)  # fica cifrado no banco
        r = self.client.post(url, {"acao": "telegram_procurar"}, follow=True)
        self.assertContains(r, "Nenhuma conversa ainda")
        self.atualizacoes = [{"message": {"chat": {"id": -100555, "type": "supergroup", "title": "Equipe técnica"}}},
                             {"message": {"chat": {"id": 42, "type": "private", "first_name": "Ed"}}}]
        r = self.client.post(url, {"acao": "telegram_procurar"}, follow=True)
        self.assertContains(r, "Equipe técnica")
        self.client.post(url, {"acao": "telegram_escolher", "chat_id": "-100555"})
        self.conta.refresh_from_db()
        self.assertTrue(self.conta.telegram_pronto)
        self.assertEqual(self.enviadas[-1]["chat_id"], "-100555")
        self.assertIn("conectado", self.enviadas[-1]["text"])
        self.client.post(url, {"acao": "telegram_teste"})
        self.assertIn("Teste", self.enviadas[-1]["text"])
        self.client.post(url, {"acao": "telegram_preferencias", "avisos": "todos"})  # sem "ativo": pausa
        self.conta.refresh_from_db()
        self.assertFalse(self.conta.telegram_pronto)
        self.assertEqual(self.conta.telegram_avisos, "todos")
        self.client.post(url, {"acao": "telegram_desconectar"})
        self.conta.refresh_from_db()
        self.assertEqual((self.conta.telegram_token, self.conta.telegram_chat_id), ("", ""))

    def test_id_da_conversa_manual(self):
        self.conta.telegram_token = self.TOKEN
        self.conta.save()
        self.client.force_login(self.staff)
        url = reverse("cad_configuracoes")
        r = self.client.post(url, {"acao": "telegram_chat_manual", "chat_id": "abc"}, follow=True)
        self.assertContains(r, "só número")
        r = self.client.post(url, {"acao": "telegram_chat_manual", "chat_id": "987654321"}, follow=True)
        self.assertContains(r, "Avisos ligados")
        self.conta.refresh_from_db()
        self.assertTrue(self.conta.telegram_pronto)
        self.assertEqual(self.enviadas[-1]["chat_id"], "987654321")

    def test_avisa_uma_vez_e_avisa_quando_normaliza(self):
        self._ligar()
        gw = Equipamento.objects.create(cliente=self.cli, nome="Roteador", categoria="gateway", ip="10.0.0.1")
        self._relatorio(gw, True)
        self._relatorio(gw, False)
        self.assertEqual(len(self.enviadas), 1)
        texto = self.enviadas[0]["text"]
        self.assertIn("Chamar técnico", texto)
        self.assertIn("Fazenda &lt;Sul&gt;", texto)  # HTML escapado
        self.assertIn("Roteador parou de responder", texto)
        self._relatorio(gw, False)  # continua fora: não repete
        self.assertEqual(len(self.enviadas), 1)
        self._relatorio(gw, True)
        self.assertEqual(len(self.enviadas), 2)
        self.assertIn("Normalizado", self.enviadas[1]["text"])

    def test_camera_fora_vai_com_a_foto(self):
        from django.utils import timezone

        from .models import FotoCamera
        self._ligar()
        cam = Equipamento.objects.create(cliente=self.cli, nome="C-07 Portão", categoria="camera", ip="10.0.0.7")
        FotoCamera.objects.create(equipamento=cam, imagem=b"\xff\xd8JPEG", capturada_em=timezone.now())
        self._relatorio(cam, True)
        self._relatorio(cam, False)
        self.assertEqual(self.enviadas, [])
        self.assertEqual(len(self.fotos), 1)
        self.assertEqual(self.fotos[0]["foto"], b"\xff\xd8JPEG")
        self.assertIn("C-07 Portão", self.fotos[0]["caption"])
        self.assertIn("Foto de", self.fotos[0]["caption"])
        # câmera sem foto: vai só o texto
        cam2 = Equipamento.objects.create(cliente=self.cli, nome="C-08", categoria="camera", ip="10.0.0.8")
        self._relatorio(cam2, True)
        self._relatorio(cam2, False)
        self.assertIn("C-08", self.enviadas[-1]["text"])

    def test_so_quedas_ignora_degradacao(self):
        self._ligar()
        self.assertEqual(self.conta.telegram_avisos, "quedas")  # padrão
        sw = Equipamento.objects.create(cliente=self.cli, nome="Switch", categoria="switch", ip="10.0.0.9")
        from .servicos import processar_relatorio

        def ciclo(lat):
            with self.captureOnCommitCallbacks(execute=True):
                processar_relatorio(self.ag, {"resultados": [
                    {"id": sw.pk, "online": True, "latencia_ms": lat, "perda_pct": 0}]})
        for _ in range(4):  # degrada e volta várias vezes: vira intermitente, mas não é queda
            ciclo(1.0)
            ciclo(5000.0)
        from .models import Evento
        self.assertEqual(Evento.objects.get(equipamento=sw).decisao, Evento.Decisao.CHAMAR_TECNICO)
        self.assertEqual(self.enviadas, [])
        sw2 = Equipamento.objects.create(cliente=self.cli, nome="Switch 2", categoria="switch", ip="10.0.0.10")
        self._relatorio(sw2, True)
        self._relatorio(sw2, False)
        self.assertEqual(len(self.enviadas), 1)
        self.assertIn("Switch 2 parou de responder", self.enviadas[0]["text"])

    def test_filtro_do_que_avisar(self):
        self._ligar()
        self.conta.telegram_cameras = False
        self.conta.telegram_avisos = "acao"
        self.conta.save()
        cam = Equipamento.objects.create(cliente=self.cli, nome="C-01", categoria="camera", ip="10.0.0.2")
        self._relatorio(cam, True)
        self._relatorio(cam, False)  # câmera isolada: aguardar
        self._relatorio(cam, True)   # e o "voltou" também não vai
        self.assertEqual(self.enviadas, [])
        self.conta.telegram_avisos = "todos"
        self.conta.save()
        cam2 = Equipamento.objects.create(cliente=self.cli, nome="C-02", categoria="camera", ip="10.0.0.3")
        self._relatorio(cam2, True)
        self._relatorio(cam2, False)
        self.assertEqual(len(self.enviadas), 1)
        self.assertIn("C-02", self.enviadas[0]["text"])

    def test_sem_telegram_nao_chama_nada(self):
        gw = Equipamento.objects.create(cliente=self.cli, nome="Roteador", categoria="gateway", ip="10.0.0.1")
        self._relatorio(gw, True)
        self._relatorio(gw, False)
        self.assertEqual(self.enviadas, [])


class SiteTest(TestCase):
    """Página inicial pública e cadastro da versão grátis."""
    DADOS = {"empresa": "Segurança Norte", "responsavel": "Ana Souza", "email": "ana@norte.com",
             "telefone": "(11) 98888-7777", "cidade": "Itu", "usuario": "ana.norte",
             "senha": "Monitor#2026x", "senha2": "Monitor#2026x", "site": ""}

    def setUp(self):
        from django.core.cache import cache
        cache.clear()

    def test_visitante_ve_a_pagina_inicial(self):
        r = self.client.get("/")
        self.assertContains(r, "Começar grátis")
        self.assertContains(r, reverse("criar_conta"))
        self.assertNotContains(self.client.get(reverse("login")), "Criar conta grátis")

    def test_cadastro_cria_conta_gratis_e_entra(self):
        from .models import Conta
        r = self.client.post(reverse("criar_conta"), self.DADOS)
        self.assertRedirects(r, reverse("cadastros"), fetch_redirect_response=False)
        conta = Conta.objects.get(origem="site")
        self.assertEqual((conta.nome, conta.responsavel, conta.cidade), ("Segurança Norte", "Ana Souza", "Itu"))
        self.assertEqual(conta.licencas.count(), 0)  # versão grátis
        u = User.objects.get(username="ana.norte")
        self.assertTrue(u.is_staff)
        self.assertEqual(u.perfil.conta, conta)
        self.assertContains(self.client.get(reverse("cadastros"), follow=True), "Bem-vindo ao E-Monitor, Ana")
        # monitora 1 cliente; o segundo pede licença
        self.client.post(reverse("cad_cliente_novo"), {"nome": "Cond. A", "chave": "A1", "ativo": "on"})
        r = self.client.post(reverse("cad_cliente_novo"), {"nome": "Cond. B", "chave": "B1", "ativo": "on"})
        self.assertEqual(Cliente.objects.filter(conta=conta).count(), 1)
        self.assertEqual(r.status_code, 200)

    def test_validacoes(self):
        User.objects.create_user("ana.norte", password="x")
        r = self.client.post(reverse("criar_conta"), {**self.DADOS, "senha2": "outra", "telefone": "123"})
        self.assertContains(r, "Este login já está em uso")
        self.assertContains(r, "As senhas não são iguais")
        self.assertContains(r, "WhatsApp com DDD")

    def test_robo_e_limite(self):
        from .models import Conta
        self.client.post(reverse("criar_conta"), {**self.DADOS, "site": "http://spam"})
        self.assertFalse(Conta.objects.filter(origem="site").exists())
        for n in range(4):
            self.client.logout()
            self.client.post(reverse("criar_conta"), {**self.DADOS, "usuario": f"u{n}"})
        self.assertEqual(Conta.objects.filter(origem="site").count(), 3)  # 3 por IP por hora

    def test_cadastro_fechado(self):
        from unittest import mock

        from django.conf import settings
        with mock.patch.object(settings, "MONITOR", {**settings.MONITOR, "CADASTRO_ABERTO": False}):
            r = self.client.post(reverse("criar_conta"), self.DADOS)
            self.assertContains(r, "cadastro está fechado")
            self.assertNotContains(self.client.get("/"), "Começar grátis")
        self.assertFalse(User.objects.filter(username="ana.norte").exists())

    def test_dono_ve_a_conta_nova_no_painel(self):
        from unittest import mock

        from django.conf import settings
        self.client.post(reverse("criar_conta"), self.DADOS)
        self.client.logout()
        dono = User.objects.create_user("dono", password="x", is_staff=True, is_superuser=True)
        self.client.force_login(dono)
        with mock.patch.object(settings, "MONITOR", {**settings.MONITOR, "DONOS": ["dono"]}):
            r = self.client.get(reverse("plataforma"))
        self.assertContains(r, "Segurança Norte")
        self.assertContains(r, "Nova · cadastro pelo site")

    def test_dono_entra_na_lista_e_acessa_pelo_id(self):
        from unittest import mock

        from django.conf import settings

        from .contas import SESSAO_CONTA
        from .models import Conta
        User.objects.create_user("edcarlos", password="Senha#forte1", is_staff=True, is_superuser=True)
        User.objects.create_user("operador", password="Senha#forte1", is_staff=True)
        revenda = Conta.objects.create(nome="Revenda Leste")
        with mock.patch.object(settings, "MONITOR", {**settings.MONITOR, "DONOS": ["administrador", "edcarlos"]}):
            r = self.client.post(reverse("login"), {"username": "edcarlos", "password": "Senha#forte1"})
            self.assertRedirects(r, reverse("plataforma"))
            r = self.client.get(reverse("plataforma"))
            self.assertContains(r, "Acessar minha plataforma")
            self.assertContains(r, revenda.codigo)
            # ID digitado em minúsculas e sem traços também vale
            r = self.client.post(reverse("plat_acessar"), {"codigo": revenda.codigo.lower().replace("-", "")})
            self.assertRedirects(r, reverse("dashboard"))
            self.assertEqual(self.client.session[SESSAO_CONTA], revenda.pk)
            r = self.client.post(reverse("plat_acessar"), {"codigo": "XXXX"}, follow=True)
            self.assertContains(r, "Nenhuma conta com o ID")
            self.client.post(reverse("plat_minha"))
            self.assertNotIn(SESSAO_CONTA, self.client.session)
            self.client.logout()
            r = self.client.post(reverse("login"), {"username": "operador", "password": "Senha#forte1"})
            self.assertRedirects(r, reverse("dashboard"))
            self.assertEqual(self.client.post(reverse("plat_acessar"), {"codigo": revenda.codigo}).status_code, 404)


class AnaliseRedeTest(TestCase):
    """"Analisar rede local": conclusões a partir das medidas do agente."""

    def _eq(self, nome, ip, depende=None, **extra):
        return {"nome": nome, "ip": ip, "categoria": "camera", "depende_de_id": depende, "mac": "", **extra}

    @staticmethod
    def _amostras(perdas=(), base=1.0, picos=()):
        return [None if i in perdas else (base + 80 if i in picos else base) for i in range(30)]

    def _rodar(self, itens, equipamentos, bases=None, rede=None, pc=None):
        from .rede_local import diagnosticar
        return diagnosticar({"rodadas": 30, "intervalo_s": 1.0, "itens": itens, "rede": rede or {}, "pc": pc or {}},
                            equipamentos, bases or {})

    def test_aparelhos_do_mesmo_switch_falham_juntos(self):
        eqs = {1: self._eq("Switch Bloco A", "10.0.0.20", categoria="switch"),
               2: self._eq("Cam A1", "10.0.0.21", 1), 3: self._eq("Cam A2", "10.0.0.22", 1),
               4: self._eq("Cam A3", "10.0.0.23", 1), 5: self._eq("Cam B1", "10.0.0.31"),
               6: self._eq("Cam B2", "10.0.0.32")}
        juntas = (3, 4, 11, 12, 20, 27)
        itens = [{"id": 1, "metodo": "icmp", "amostras": self._amostras()}]
        itens += [{"id": i, "metodo": "icmp", "amostras": self._amostras(juntas)} for i in (2, 3, 4)]
        itens += [{"id": i, "metodo": "icmp", "amostras": self._amostras()} for i in (5, 6)]
        itens += [{"extra": "gateway_pc", "ip": "10.0.0.1", "metodo": "icmp", "amostras": self._amostras()},
                  {"extra": "internet", "ip": "8.8.8.8", "metodo": "icmp", "amostras": self._amostras(base=12)}]
        r = self._rodar(itens, eqs)
        primeira = r["conclusoes"][0]
        self.assertEqual(primeira["titulo"], "Problema provável em Switch Bloco A")
        self.assertEqual(sorted(primeira["aparelhos"]), ["Cam A1", "Cam A2", "Cam A3"])
        self.assertEqual(r["resumo"]["grupos"], 1)
        self.assertEqual(r["resumo"]["ok"], 3)
        self.assertNotIn("Problema isolado", " ".join(c["titulo"] for c in r["conclusoes"]))

    def test_tudo_falhando_junto_aponta_o_pc_do_agente(self):
        eqs = {i: self._eq(f"Cam {i}", f"10.0.0.{20 + i}") for i in range(1, 7)}
        juntas = (2, 9, 15, 22)
        itens = [{"id": i, "metodo": "icmp", "amostras": self._amostras(juntas)} for i in eqs]
        itens.append({"extra": "gateway_pc", "ip": "10.0.0.1", "metodo": "icmp", "amostras": self._amostras(juntas)})
        r = self._rodar(itens, eqs, pc={"placas": [{"nome": "Ethernet", "descricao": "Realtek", "velocidade": "100 Mbps",
                                                    "full_duplex": True, "erros_rx": 12, "erros_tx": 0}]})
        c = r["conclusoes"][0]
        self.assertEqual(c["titulo"], "Quase toda a rede falha nos mesmos instantes")
        self.assertIn("inclusive o roteador", c["texto"])
        self.assertIn("100 Mbps", c["acao"])
        self.assertIn("12 erros", c["acao"])

    def test_internet_ruim_com_rede_boa_e_problema_isolado(self):
        eqs = {1: self._eq("Cam 1", "10.0.0.21", mac="AA:BB:CC:00:00:01"), 2: self._eq("Cam 2", "10.0.0.22"),
               3: self._eq("NVR", "10.0.0.5"), 4: self._eq("Cam travada", "10.0.0.24"),
               5: self._eq("Cam sumida", "10.0.0.25")}
        itens = [{"id": 1, "metodo": "icmp", "amostras": self._amostras()},
                 {"id": 2, "metodo": "icmp", "amostras": self._amostras(base=40)},
                 {"id": 3, "metodo": "icmp", "amostras": self._amostras()},
                 {"id": 4, "metodo": "nenhum", "amostras": [None] * 30},
                 {"id": 5, "metodo": "nenhum", "amostras": [None] * 30},
                 {"extra": "gateway_pc", "ip": "10.0.0.1", "metodo": "icmp", "amostras": self._amostras()},
                 {"extra": "internet", "ip": "8.8.8.8", "metodo": "icmp",
                  "amostras": self._amostras(perdas=range(0, 30, 3), base=15)}]
        rede = {"faixas": ["10.0.0.0/24"], "aparelhos": [
            {"ip": "10.0.0.21", "mac": "aa-bb-cc-00-00-99"}, {"ip": "10.0.0.24", "mac": "AA:BB:CC:00:00:24"},
            {"ip": "10.0.0.77", "mac": "44:19:B6:12:34:56", "ping_ms": 2.0}]}
        r = self._rodar(itens, eqs, bases={2: 2.0}, rede=rede)
        titulos = [c["titulo"] for c in r["conclusoes"]]
        self.assertIn("Internet instável", titulos)
        self.assertIn("Problema isolado em Cam 2", titulos)  # 40 ms contra o normal de 2 ms
        self.assertIn("Aparelhos na rede, mas sem responder", titulos)
        self.assertIn("Aparelhos que não responderam", titulos)
        self.assertIn("IP com outro aparelho", titulos)
        self.assertEqual(r["rede"]["nao_cadastrados"][0]["fabricante"], "Hikvision")
        cam2 = next(a for a in r["aparelhos"] if a["nome"] == "Cam 2")
        self.assertEqual(cam2["nota"], "ruim")
        self.assertIn("20× acima do normal", cam2["motivos"][0])

    def test_rede_saudavel(self):
        eqs = {1: self._eq("Cam 1", "10.0.0.21")}
        r = self._rodar([{"id": 1, "metodo": "icmp", "amostras": self._amostras()}], eqs)
        self.assertEqual(r["conclusoes"][0]["gravidade"], "ok")

    def test_fluxo_pedido_agente_resultado(self):
        from .models import AnaliseRede
        staff = User.objects.create_user("s", password="x", is_staff=True)
        cli = Cliente.objects.create(nome="Villas", chave="AN-1")
        ag = Agente.objects.create(cliente=cli, versao="1.0.18")
        cam = Equipamento.objects.create(cliente=cli, nome="Cam 1", categoria="camera", ip="10.0.0.21")
        self.client.force_login(staff)
        url = reverse("api_analise_rede", args=[cli.chave])
        self.assertEqual(self.client.get(url).json()["atual"]["estado"], "nenhuma")
        from django.utils import timezone
        Agente.objects.filter(pk=ag.pk).update(ultimo_contato=timezone.now())
        r = self.client.post(url)
        self.assertEqual(r.status_code, 409)  # 1.0.18 ainda não sabe analisar
        self.assertIn("1.0.19", r.json()["erro"])
        Agente.objects.filter(pk=ag.pk).update(versao="1.0.19")
        self.assertEqual(self.client.post(url).json()["analise"]["estado"], "pedida")
        self.assertEqual(self.client.post(url).json()["analise"]["estado"], "pedida")  # não duplica
        self.assertEqual(AnaliseRede.objects.count(), 1)
        ag.refresh_from_db()
        self.assertEqual(ag.comando, "analisar_rede")

        auth = {"HTTP_AUTHORIZATION": f"Token {ag.token}"}
        rel = self.client.post(reverse("api_agente_relatorio"), data=json.dumps({"resultados": []}),
                               content_type="application/json", **auth)
        self.assertEqual(rel.json()["comando"], "analisar_rede")
        envio = reverse("api_agente_analise_rede")
        self.client.post(envio, data=json.dumps({"estado": "andamento"}), content_type="application/json", **auth)
        self.assertEqual(self.client.get(url).json()["atual"]["estado"], "andamento")
        dados = {"rodadas": 30, "intervalo_s": 1.0, "duracao_s": 41,
                 "itens": [{"id": cam.pk, "metodo": "icmp", "amostras": [1.0] * 30}],
                 "rede": {"faixas": ["10.0.0.0/24"], "aparelhos": []}, "pc": {}}
        self.client.post(envio, data=json.dumps({"estado": "pronta", "dados": dados}),
                         content_type="application/json", **auth)
        resp = self.client.get(url).json()
        self.assertEqual(resp["atual"]["estado"], "pronta")
        self.assertEqual(resp["ultima_pronta"]["resultado"]["resumo"]["ok"], 1)
        # Outra conta não vê a análise deste cliente.
        from .models import Conta, PerfilUsuario
        outra = Conta.objects.create(nome="Outra")
        intruso = User.objects.create_user("i", password="x", is_staff=True)
        PerfilUsuario.objects.create(usuario=intruso, conta=outra)
        self.client.force_login(intruso)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_usa_o_agente_online_mais_novo_e_nao_o_primeiro(self):
        from django.utils import timezone
        staff = User.objects.create_user("s", password="x", is_staff=True)
        cli = Cliente.objects.create(nome="Fazenda", chave="AN-2")
        velho = Agente.objects.create(cliente=cli, versao="1.0.18")  # instalação antiga, sem contato
        novo = Agente.objects.create(cliente=cli, versao="1.0.19", ultimo_contato=timezone.now())
        self.client.force_login(staff)
        r = self.client.post(reverse("api_analise_rede", args=[cli.chave]))
        self.assertEqual(r.status_code, 200, r.content)
        velho.refresh_from_db()
        novo.refresh_from_db()
        self.assertEqual((velho.comando or "", novo.comando), ("", "analisar_rede"))

    def test_relatorio_pdf(self):
        from django.utils import timezone
        from .models import AnaliseRede
        from . import rede_local
        staff = User.objects.create_user("s", password="x", is_staff=True)
        cli = Cliente.objects.create(nome="Fazenda", chave="AN-3")
        sw = Equipamento.objects.create(cliente=cli, nome="Switch Galpão", categoria="switch", ip="10.0.0.2")
        cams = [Equipamento.objects.create(cliente=cli, nome=f"Cam {i}", categoria="camera", ip=f"10.0.0.{20 + i}",
                                           depende_de=sw, modelo="VIP 1230") for i in range(3)]
        falha = [1.0] * 30
        for i in (3, 9, 15, 21):
            falha[i] = None
        dados = {"rodadas": 30, "intervalo_s": 1.0,
                 "itens": [{"id": sw.pk, "amostras": [1.0] * 30}] + [{"id": c.pk, "amostras": falha} for c in cams]
                 + [{"id": Equipamento.objects.create(cliente=cli, nome=f"Boa {i}", categoria="camera",
                                                       ip=f"10.0.0.{40 + i}").pk, "amostras": [1.0] * 30}
                    for i in range(4)],
                 "rede": {"faixas": [], "aparelhos": []}, "pc": {}}
        an = AnaliseRede.objects.create(cliente=cli, estado=AnaliseRede.Estado.PRONTA, dados=dados,
                                        concluida_em=timezone.now())
        rede_local.processar(an)
        an.save()
        url = reverse("relatorio_analise_rede", args=[cli.chave, an.pk])
        self.assertEqual(self.client.get(url).status_code, 302)  # precisa de login
        self.client.force_login(staff)
        html = self.client.get(url).content.decode()
        self.assertIn("Itens para orçamento", html)
        self.assertIn("Problema provável em Switch Galpão", html)
        self.assertIn("<b>Switch Galpão</b>", html)  # suspeito no orçamento
        self.assertIn("VIP 1230", html)
        self.assertIn('class="t-x"', html)
        # Análise não pronta ou de outro cliente: 404.
        outro = Cliente.objects.create(nome="Outro", chave="AN-4")
        self.assertEqual(self.client.get(reverse("relatorio_analise_rede", args=[outro.chave, an.pk])).status_code, 404)
