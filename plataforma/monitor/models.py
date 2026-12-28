import secrets
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from .cripto import cifrar, decifrar


class Status(models.TextChoices):
    ONLINE = "online", "Online"
    DEGRADADO = "degradado", "Degradado"
    OFFLINE = "offline", "Offline"
    DESCONHECIDO = "desconhecido", "Sem dados"


# Ordem de gravidade usada para calcular o "pior status" de um cliente.
GRAVIDADE_STATUS = {
    Status.ONLINE: 0,
    Status.DESCONHECIDO: 1,
    Status.DEGRADADO: 2,
    Status.OFFLINE: 3,
}


def gerar_codigo_instalacao():
    alfabeto = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    bruto = "".join(secrets.choice(alfabeto) for _ in range(12))
    return "-".join(bruto[i:i + 4] for i in range(0, 12, 4))


class Conta(models.Model):
    """Empresa que usa a plataforma (revenda / integradora). Cada conta tem os
    próprios clientes, usuários e licenças. A conta principal é a do dono."""
    nome = models.CharField("empresa", max_length=150)
    codigo = models.CharField("código da conta", max_length=20, unique=True,
                              default=gerar_codigo_instalacao, editable=False,
                              help_text="Vai nas chaves de licença: a chave só ativa nesta conta.")
    principal = models.BooleanField(default=False, editable=False)
    responsavel = models.CharField("responsável", max_length=100, blank=True)
    documento = models.CharField("CNPJ / CPF", max_length=30, blank=True)
    email = models.EmailField("e-mail", blank=True)
    telefone = models.CharField(max_length=30, blank=True)
    cidade = models.CharField(max_length=80, blank=True)
    mensalidade = models.DecimalField("mensalidade (R$)", max_digits=10, decimal_places=2,
                                      null=True, blank=True)
    dia_vencimento = models.PositiveSmallIntegerField("dia do vencimento", null=True, blank=True)
    pago_ate = models.DateField("mensalidade paga até", null=True, blank=True)
    suspensa = models.BooleanField(
        default=False, help_text="Bloqueia cadastros novos. O monitoramento do que já existe continua.")
    observacoes = models.TextField("observações", blank=True)
    ativa = models.BooleanField(default=True)
    criada_em = models.DateTimeField(auto_now_add=True)
    origem = models.CharField(max_length=10, default="manual", editable=False,
                              help_text="manual = criada pelo dono; site = cadastro pela página inicial.")

    # Avisos no Telegram (Configurações > Telegram). O token do bot fica cifrado.
    class AvisosTelegram(models.TextChoices):
        QUEDAS = "quedas", "Só quedas e disparos (para mandar técnico)"
        ACAO = "acao", "Tudo que precisa de alguma ação (inclui degradação)"
        TODOS = "todos", "Todos os problemas"

    telegram_ativo = models.BooleanField(default=False)
    telegram_token_cifrado = models.CharField(max_length=400, blank=True, editable=False)
    telegram_bot = models.CharField(max_length=80, blank=True, editable=False)
    telegram_chat_id = models.CharField(max_length=40, blank=True)
    telegram_chat_nome = models.CharField(max_length=150, blank=True)
    telegram_avisos = models.CharField(max_length=10, choices=AvisosTelegram.choices, default=AvisosTelegram.QUEDAS)
    telegram_normalizou = models.BooleanField(
        default=True, help_text="Avisa também quando o problema avisado se resolve.")
    telegram_cameras = models.BooleanField(
        default=True, help_text="Avisa sempre que uma câmera para de responder, com a última foto dela.")
    telegram_site = models.CharField(max_length=200, blank=True, editable=False,
                                     help_text="Endereço da plataforma usado nos links das mensagens.")

    class Meta:
        ordering = ["-principal", "nome"]

    def __str__(self):
        return self.nome

    @property
    def telegram_token(self):
        return decifrar(self.telegram_token_cifrado)

    @telegram_token.setter
    def telegram_token(self, valor):
        self.telegram_token_cifrado = cifrar(valor)

    @property
    def telegram_pronto(self):
        return self.telegram_ativo and bool(self.telegram_token_cifrado and self.telegram_chat_id)

    @property
    def pagamento(self):
        """(situação, texto): em_dia, vence_logo, atrasada ou sem_cobranca."""
        if self.principal or not self.mensalidade:
            return "sem_cobranca", "Sem mensalidade"
        if not self.pago_ate:
            return "atrasada", "Nenhum pagamento registrado"
        dias = (self.pago_ate - timezone.localdate()).days
        if dias < 0:
            return "atrasada", f"Atrasada há {-dias} dia{'s' if -dias != 1 else ''}"
        if dias <= 5:
            return "vence_logo", ("Vence hoje" if dias == 0 else f"Vence em {dias} dia{'s' if dias != 1 else ''}")
        return "em_dia", f"Em dia até {self.pago_ate:%d/%m/%Y}"


def conta_principal():
    conta = Conta.objects.filter(principal=True).first()
    if conta:
        return conta
    config = Configuracao.objects.filter(pk=1).first()
    return Conta.objects.create(principal=True, nome=(config and config.empresa) or "Minha empresa",
                                codigo=config.instalacao if config else gerar_codigo_instalacao())


def conta_principal_id():
    # Só o pk: as migrações antigas chamam esta função antes das colunas novas existirem.
    pk = Conta.objects.filter(principal=True).values_list("pk", flat=True).first()
    return pk if pk is not None else conta_principal().pk


class PerfilUsuario(models.Model):
    """Conta a que o usuário pertence. Usuário sem perfil é da conta principal."""
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil")
    conta = models.ForeignKey(Conta, on_delete=models.CASCADE, related_name="perfis")

    def __str__(self):
        return f"{self.usuario} → {self.conta}"


class Pagamento(models.Model):
    """Mensalidade recebida de uma conta."""
    conta = models.ForeignKey(Conta, on_delete=models.CASCADE, related_name="pagamentos")
    valor = models.DecimalField(max_digits=10, decimal_places=2)
    pago_em = models.DateField("pago em")
    referente_ate = models.DateField("libera até")
    observacao = models.CharField("observação", max_length=200, blank=True)
    registrado_por = models.CharField(max_length=150, blank=True)
    registrado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-pago_em", "-registrado_em"]

    def __str__(self):
        return f"{self.conta} · R$ {self.valor} em {self.pago_em:%d/%m/%Y}"


class Cliente(models.Model):
    conta = models.ForeignKey(Conta, on_delete=models.PROTECT, related_name="clientes",
                              default=conta_principal_id)
    nome = models.CharField(max_length=150)
    chave = models.CharField(
        "chave de monitoramento", max_length=30,
        help_text="Código curto que identifica o cliente na busca (ex.: MS-0001).",
    )
    cidade = models.CharField(max_length=80, blank=True)
    endereco = models.CharField("endereço", max_length=200, blank=True)
    contato_nome = models.CharField("contato", max_length=100, blank=True)
    contato_telefone = models.CharField("telefone", max_length=30, blank=True)
    portaria_remota = models.BooleanField(default=False)
    gold = models.BooleanField("cliente GOLD", default=False,
                               help_text="Mostra a medalha dourada ao lado do nome no painel.")
    observacoes = models.TextField("observações", blank=True)
    instalacao_prevista = models.DateField(
        "instalação prevista", null=True, blank=True,
        help_text="Quando o agente e os equipamentos devem entrar no ar.")
    ativo = models.BooleanField(default=True)
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["nome"]
        constraints = [models.UniqueConstraint(fields=["conta", "chave"], name="cliente_chave_por_conta")]

    def __str__(self):
        return f"{self.chave} · {self.nome}"


def gerar_token():
    return secrets.token_urlsafe(32)


class Agente(models.Model):
    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="agentes")
    nome = models.CharField(max_length=80, default="Agente principal")
    token = models.CharField(max_length=64, unique=True, default=gerar_token, editable=False)
    intervalo_segundos = models.PositiveIntegerField(
        "intervalo de checagem (s)", default=30,
    )
    falhas_para_offline = models.PositiveSmallIntegerField(
        default=3, help_text="Falhas seguidas antes de declarar um equipamento offline.",
    )
    hostname = models.CharField(max_length=100, blank=True)
    ip_local = models.GenericIPAddressField(null=True, blank=True)
    ip_publico = models.GenericIPAddressField(null=True, blank=True)
    versao = models.CharField(max_length=20, blank=True)
    ultimo_contato = models.DateTimeField(null=True, blank=True)
    marcado_offline = models.BooleanField(default=False, editable=False)
    ativo = models.BooleanField(default=True)

    # Informado pelo próprio agente a cada relatório.
    sistema = models.CharField(max_length=100, blank=True)
    iniciado_em = models.DateTimeField(null=True, blank=True)
    pausado = models.BooleanField(default=False)

    # Controle remoto: o comando fica pendente até o próximo relatório do agente,
    # que o recebe na resposta (a conexão continua sendo só de dentro para fora).
    class Comando(models.TextChoices):
        REINICIAR = "reiniciar", "Reiniciar"
        PAUSAR = "pausar", "Pausar"
        RETOMAR = "retomar", "Retomar"
        RECARREGAR = "recarregar", "Recarregar cadastro"
        FOTOS = "fotos", "Tirar fotos das câmeras"
        ATUALIZAR = "atualizar", "Atualizar o agente"
        ANALISAR_REDE = "analisar_rede", "Analisar a rede local"

    comando = models.CharField(max_length=20, choices=Comando.choices, blank=True)
    comando_pedido_em = models.DateTimeField(null=True, blank=True)
    comando_pedido_por = models.CharField(max_length=150, blank=True)
    comando_entregue = models.CharField(max_length=20, choices=Comando.choices, blank=True)
    comando_entregue_em = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.nome} ({self.cliente.chave})"

    @property
    def limite_silencio(self):
        tolerancia = settings.MONITOR["AGENTE_TOLERANCIA_INTERVALOS"]
        return timedelta(seconds=max(self.intervalo_segundos, 10) * tolerancia)

    @property
    def online(self):
        if not self.ultimo_contato:
            return False
        return timezone.now() - self.ultimo_contato <= self.limite_silencio


class Equipamento(models.Model):
    class Categoria(models.TextChoices):
        GATEWAY = "gateway", "Gateway / roteador"
        SERVIDOR = "servidor", "Servidor"
        GRAVADOR = "gravador", "DVR / NVR"
        CAMERA = "camera", "Câmera"
        SWITCH = "switch", "Switch gerenciável"
        OLT = "olt", "OLT (fibra óptica)"
        ALARME = "alarme", "Central de alarme"
        ACESSO = "acesso", "Controladora de acesso"
        FACIAL = "facial", "Leitor facial"
        PERIMETRO = "perimetro", "Defesa perimetral (cerca / fibra)"
        INTERFONE = "interfone", "Interfone / porteiro"
        PABX = "pabx", "Central telefônica (PABX)"
        AUDIO = "audio", "Corneta / caixa de som IP"
        AUTOMACAO = "automacao", "Módulo de automação (I/O)"
        OUTRO = "outro", "Outro"

    class Fabricante(models.TextChoices):
        HIKVISION = "hikvision", "Hikvision"
        DAHUA = "dahua", "Dahua"
        INTELBRAS = "intelbras", "Intelbras"
        MIKROTIK = "mikrotik", "MikroTik"
        COMMBOX = "commbox", "Commbox"
        ALFASENSE = "alfasense", "A\\SENSE (Alfasense)"
        OUTRO = "outro", "Outro"

    class Driver(models.TextChoices):
        AUTO = "auto", "Detectar automaticamente"
        HIKVISION = "hikvision_isapi", "Hikvision ISAPI"
        DAHUA = "dahua_cgi", "Dahua / Intelbras CGI"
        MIKROTIK = "mikrotik", "MikroTik (REST / API)"
        PABX_SIP = "pabx_sip", "Central telefônica SIP (CIP 850 e outras)"
        COMMBOX = "commbox_mio", "Commbox MIO (MIO-100 / 400 / 800)"
        OLT_INTELBRAS = "intelbras_olt", "OLT Intelbras EPON (4840 E) via Telnet"
        ALFASENSE = "alfasense", "Alfasense (disparos por HTTP no agente)"
        GENERICO = "generico", "Genérico (ping e portas)"

    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="equipamentos")
    agente = models.ForeignKey(
        Agente, on_delete=models.SET_NULL, null=True, blank=True, related_name="equipamentos",
        help_text="Agente que testa este equipamento. Vazio = primeiro agente do cliente.",
    )
    nome = models.CharField(max_length=100)
    categoria = models.CharField(max_length=20, choices=Categoria.choices)
    fabricante = models.CharField(max_length=20, choices=Fabricante.choices, default=Fabricante.OUTRO)
    modelo = models.CharField(max_length=80, blank=True)
    driver = models.CharField(max_length=20, choices=Driver.choices, default=Driver.AUTO)
    ip = models.CharField("IP / host", max_length=100)
    porta_http = models.PositiveIntegerField(default=80)
    usar_https = models.BooleanField(default=False)
    portas_extras = models.CharField(
        max_length=100, blank=True,
        help_text="Portas TCP adicionais a testar, separadas por vírgula (ex.: 554,8000).",
    )
    usuario = models.CharField(max_length=60, blank=True)
    senha_cifrada = models.TextField(blank=True, editable=False)
    depende_de = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="dependentes",
        help_text="Equipamento do qual este depende (ex.: switch onde a câmera está ligada).",
    )
    critico = models.BooleanField(
        default=False, help_text="Queda deste equipamento sempre gera prioridade alta.",
    )
    ativo = models.BooleanField(default=True)
    ordem = models.PositiveIntegerField(default=0)
    canais_em_uso = models.PositiveSmallIntegerField(
        "canais em uso", null=True, blank=True,
        help_text="DVR/NVR e centrais: quantos canais conferir (os primeiros). "
                  "Vazio = todos; 0 = não mostrar canais.",
    )

    # Estado atual (preenchido pelos relatórios do agente)
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.DESCONHECIDO)
    status_desde = models.DateTimeField(null=True, blank=True)
    ultimo_check = models.DateTimeField(null=True, blank=True)
    latencia_ms = models.FloatField(null=True, blank=True)
    perda_pct = models.FloatField(null=True, blank=True)
    firmware = models.CharField(max_length=80, blank=True)
    serial = models.CharField(max_length=80, blank=True)
    mac = models.CharField(max_length=30, blank=True)
    detalhes = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["ordem", "nome"]
        indexes = [models.Index(fields=["cliente", "status"])]

    def __str__(self):
        return f"{self.nome} ({self.ip})"

    @property
    def senha(self):
        return decifrar(self.senha_cifrada)

    @senha.setter
    def senha(self, valor):
        self.senha_cifrada = cifrar(valor)

    def lista_portas(self):
        portas = []
        for parte in self.portas_extras.split(","):
            parte = parte.strip()
            if parte.isdigit():
                portas.append(int(parte))
        return portas


class LinkWAN(models.Model):
    """Dados contratados de um link de internet. Opcional: sem cadastro o agente
    detecta os links pelas rotas padrão do roteador."""
    equipamento = models.ForeignKey(Equipamento, on_delete=models.CASCADE, related_name="links")
    interface = models.CharField(
        max_length=50, help_text="Nome da interface no roteador (ex.: ether1, pppoe-out1). Com PPPoE, pode ser a porta ou o PPPoE.",
    )
    nome = models.CharField(max_length=60, blank=True, help_text="Como aparece na tela (ex.: Vivo Fibra).")
    provedor = models.CharField(max_length=60, blank=True)
    download_mbps = models.PositiveIntegerField("download contratado (Mbps)", null=True, blank=True)
    upload_mbps = models.PositiveIntegerField("upload contratado (Mbps)", null=True, blank=True)
    alvo_ping = models.CharField(max_length=60, blank=True, help_text="Padrão: 8.8.8.8")
    tabela_roteamento = models.CharField(
        max_length=60, blank=True,
        help_text="Tabela de rotas que sai por este link. Com ela o agente testa a internet "
                  "de verdade por este link, e não só o gateway do provedor.",
    )
    contato_operadora = models.CharField("suporte da operadora", max_length=100, blank=True)
    designacao = models.CharField("designação / contrato", max_length=60, blank=True)

    class Meta:
        verbose_name = "link de internet"
        verbose_name_plural = "links de internet"
        unique_together = [("equipamento", "interface")]

    def __str__(self):
        return self.nome or self.interface


class MetricaLink(models.Model):
    equipamento = models.ForeignKey(Equipamento, on_delete=models.CASCADE, related_name="metricas_link")
    interface = models.CharField(max_length=50)
    ts = models.DateTimeField(default=timezone.now, db_index=True)
    status = models.CharField(max_length=15)
    principal = models.BooleanField(default=False)
    rx_bps = models.BigIntegerField(null=True)
    tx_bps = models.BigIntegerField(null=True)
    latencia_ms = models.FloatField(null=True)
    perda_pct = models.FloatField(null=True)

    class Meta:
        indexes = [models.Index(fields=["equipamento", "interface", "ts"])]


class Metrica(models.Model):
    equipamento = models.ForeignKey(Equipamento, on_delete=models.CASCADE, related_name="metricas")
    ts = models.DateTimeField(default=timezone.now, db_index=True)
    online = models.BooleanField()
    latencia_ms = models.FloatField(null=True)
    perda_pct = models.FloatField(null=True)

    class Meta:
        indexes = [models.Index(fields=["equipamento", "ts"])]


class AnaliseRede(models.Model):
    """"Analisar rede local": o agente mede todos os aparelhos juntos e a plataforma
    cruza as medidas para apontar onde está o problema (ver rede_local.py)."""

    class Estado(models.TextChoices):
        PEDIDA = "pedida", "Aguardando o agente"
        ANDAMENTO = "andamento", "Medindo a rede"
        PRONTA = "pronta", "Pronta"
        ERRO = "erro", "Erro"

    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="analises_rede")
    agente = models.ForeignKey(Agente, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    estado = models.CharField(max_length=10, choices=Estado.choices, default=Estado.PEDIDA)
    pedida_em = models.DateTimeField(default=timezone.now)
    pedida_por = models.CharField(max_length=150, blank=True)
    iniciada_em = models.DateTimeField(null=True, blank=True)
    concluida_em = models.DateTimeField(null=True, blank=True)
    erro = models.CharField(max_length=300, blank=True)
    dados = models.JSONField(default=dict, blank=True)       # o que o agente mediu
    resultado = models.JSONField(default=dict, blank=True)   # conclusões e números para a tela

    class Meta:
        ordering = ["-pedida_em"]
        verbose_name = "análise da rede"
        verbose_name_plural = "análises da rede"

    def __str__(self):
        return f"Análise da rede de {self.cliente} ({self.pedida_em:%d/%m %H:%M})"


class Evento(models.Model):
    class Tipo(models.TextChoices):
        EQUIP_OFFLINE = "equipamento_offline", "Equipamento offline"
        EQUIP_ONLINE = "equipamento_online", "Equipamento voltou"
        DEGRADADO = "degradado", "Conexão degradada"
        SERVICO_PARADO = "servico_parado", "Serviço do equipamento parou"
        LINK_OFFLINE = "link_offline", "Link de internet caiu"
        LINK_ONLINE = "link_online", "Link de internet voltou"
        LINK_INSTAVEL = "link_instavel", "Link de internet instável"
        LINK_SATURADO = "link_saturado", "Link de internet saturado"
        FAILOVER = "failover", "Failover para link reserva"
        FAILOVER_RETORNO = "failover_retorno", "Voltou para o link principal"
        CANAL_OFFLINE = "canal_offline", "Câmera sem sinal no gravador"
        HDD_ERRO = "hdd_erro", "Falha de HD"
        VIDEO_PERDIDO = "video_perdido", "Perda de vídeo"
        CONFLITO_IP = "conflito_ip", "Conflito de IP"
        AGENTE_OFFLINE = "agente_offline", "Agente sem contato"
        AGENTE_ONLINE = "agente_online", "Agente voltou"
        FALHA_GERAL = "falha_geral", "Queda geral no local"
        ALARME_DISPARO = "alarme_disparo", "Central de alarme disparou"
        ALARME_ESTADO = "alarme_estado", "Central armada / desarmada"
        ONU_OFFLINE = "onu_offline", "ONU caiu"
        PERIMETRO_INTRUSAO = "perimetro_intrusao", "Intrusão no perímetro"
        PERIMETRO_FIBRA = "perimetro_fibra", "Fibra do perímetro rompida"
        PON_QUEDA = "pon_queda", "Várias ONUs caíram na mesma PON"
        ONU_SINAL = "onu_sinal", "Sinal óptico fraco na ONU"
        OUTRO = "outro", "Outro"

    class Severidade(models.TextChoices):
        INFO = "info", "Informativo"
        AVISO = "aviso", "Aviso"
        CRITICO = "critico", "Crítico"

    class Decisao(models.TextChoices):
        PENDENTE = "pendente", "Em análise"
        CHAMAR_TECNICO = "chamar_tecnico", "Chamar técnico"
        ACAO_REMOTA = "acao_remota", "Ação remota"
        AVISAR_CLIENTE = "avisar_cliente", "Avisar cliente"
        ACIONAR_OPERADORA = "acionar_operadora", "Abrir chamado na operadora"
        AGUARDAR = "aguardar", "Aguardar"
        NENHUMA = "nenhuma", "Sem ação"

    TIPOS_RECUPERACAO = {Tipo.EQUIP_ONLINE, Tipo.AGENTE_ONLINE, Tipo.LINK_ONLINE, Tipo.FAILOVER_RETORNO}
    # Só registro no histórico: não são problema nem pedem decisão.
    TIPOS_INFORMATIVOS = {Tipo.ALARME_ESTADO}
    # Falhas do próprio equipamento, da mais grave para a mais leve. Viram um
    # incidente só: oscilar entre elas não abre evento novo.
    FALHAS_EQUIPAMENTO = (Tipo.EQUIP_OFFLINE, Tipo.SERVICO_PARADO, Tipo.DEGRADADO)

    cliente = models.ForeignKey(Cliente, on_delete=models.CASCADE, related_name="eventos")
    equipamento = models.ForeignKey(
        Equipamento, on_delete=models.SET_NULL, null=True, blank=True, related_name="eventos",
    )
    tipo = models.CharField(max_length=30, choices=Tipo.choices)
    severidade = models.CharField(max_length=10, choices=Severidade.choices, default=Severidade.AVISO)
    titulo = models.CharField(max_length=200)
    detalhe = models.TextField(blank=True)
    origem = models.CharField(max_length=20, default="agente")
    referencia = models.CharField(
        max_length=60, blank=True, db_index=True,
        help_text="Parte do equipamento a que o evento se refere (ex.: link:ether1).",
    )
    criado_em = models.DateTimeField(default=timezone.now, db_index=True)
    resolvido_em = models.DateTimeField(null=True, blank=True)
    ocorrencias = models.PositiveIntegerField(
        default=1, help_text="Quantas vezes o problema se repetiu dentro deste mesmo incidente.",
    )
    ultima_ocorrencia = models.DateTimeField(default=timezone.now, db_index=True)

    decisao = models.CharField(max_length=20, choices=Decisao.choices, default=Decisao.PENDENTE)
    prioridade = models.PositiveSmallIntegerField(null=True, blank=True, help_text="1 = mais urgente")
    justificativa = models.TextField(blank=True)
    analisado_por = models.CharField(max_length=20, blank=True)  # "regra" ou "ia"
    analisado_em = models.DateTimeField(null=True, blank=True)
    aguarda_ia = models.BooleanField(
        default=False, db_index=True,
        help_text="As regras já decidiram; falta a revisão da IA (modo painel).",
    )
    tecnico_acionado_em = models.DateTimeField(null=True, blank=True)
    notificado_em = models.DateTimeField(null=True, blank=True, help_text="Quando foi avisado no Telegram.")
    notificado_decisao = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ["-ultima_ocorrencia"]
        indexes = [
            models.Index(fields=["cliente", "-criado_em"]),
            models.Index(fields=["tipo", "criado_em"]),
        ]

    def __str__(self):
        return self.titulo

    @property
    def e_problema(self):
        return self.tipo not in self.TIPOS_RECUPERACAO | self.TIPOS_INFORMATIVOS


class Configuracao(models.Model):
    """Configuração única da instalação (sempre pk=1)."""
    instalacao = models.CharField("código da instalação", max_length=20, unique=True,
                                  default=gerar_codigo_instalacao, editable=False)
    empresa = models.CharField("empresa", max_length=150, blank=True,
                               help_text="Nome da empresa que opera o monitoramento.")
    # Agente enviado pelo dono (instalador .exe assinado): os agentes se atualizam para ele.
    agente_versao = models.CharField(max_length=20, blank=True)
    agente_sha256 = models.CharField(max_length=64, blank=True)
    agente_assinatura = models.CharField(max_length=200, blank=True)
    agente_enviado_em = models.DateTimeField(null=True, blank=True)
    atualizacao_automatica = models.BooleanField(
        default=True, help_text="Os agentes Windows (.exe) se atualizam sozinhos para a versão enviada.")

    class Meta:
        verbose_name = "configuração"
        verbose_name_plural = "configuração"

    def __str__(self):
        return f"Instalação {self.instalacao}"

    @classmethod
    def atual(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Licenca(models.Model):
    """Licença ativada. Cada uma libera um número de clientes monitorados na conta."""
    conta = models.ForeignKey(Conta, on_delete=models.CASCADE, related_name="licencas",
                              default=conta_principal_id)
    codigo = models.CharField("código", max_length=40, unique=True)
    chave = models.TextField(editable=False)
    titular = models.CharField(max_length=150, blank=True)
    clientes = models.PositiveIntegerField("clientes liberados")
    validade = models.DateField(null=True, blank=True)
    emitida_em = models.DateField(null=True, blank=True)
    ativada_em = models.DateTimeField(auto_now_add=True)
    ativada_por = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["-ativada_em"]
        verbose_name = "licença"

    def __str__(self):
        return f"{self.codigo} ({self.clientes} clientes)"

    @property
    def vigente(self):
        return self.validade is None or self.validade >= timezone.localdate()


class FotoCamera(models.Model):
    """Última foto enviada pelo agente (uma por câmera, sobrescrita): mostra o local
    da câmera no card para facilitar a manutenção."""
    equipamento = models.OneToOneField(Equipamento, on_delete=models.CASCADE, related_name="foto",
                                       primary_key=True)
    imagem = models.BinaryField()
    capturada_em = models.DateTimeField()

    class Meta:
        verbose_name = "foto da câmera"
        verbose_name_plural = "fotos das câmeras"


class LicencaEmitida(models.Model):
    """Histórico das licenças geradas pelo gerador da plataforma (quem vende)."""
    codigo = models.CharField("código", max_length=40, unique=True)
    instalacao = models.CharField("instalação", max_length=20)
    clientes = models.PositiveIntegerField()
    titular = models.CharField(max_length=150, blank=True)
    validade = models.DateField(null=True, blank=True)
    chave = models.TextField()
    emitida_em = models.DateTimeField(auto_now_add=True)
    emitida_por = models.CharField(max_length=150)

    class Meta:
        ordering = ["-emitida_em"]
        verbose_name = "licença emitida"
        verbose_name_plural = "licenças emitidas"

    def __str__(self):
        return f"{self.codigo} → {self.instalacao}"
