"""Painel do dono da plataforma: as contas dos clientes dele (quantos clientes cada
uma monitora, licenças, mensalidade, próximas instalações), a versão do agente que
todos devem rodar e o gerador de licenças. Só para os logins em MONITOR_DONOS; para
qualquer outro usuário essas páginas não existem (404)."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import atualizacao, cadastros, licenca
from .cadastros import INSTALADOR_MAX, MARCADOR_CONFIG, _data, _qtd, _secoes, info_instalador, usuarios_da_conta
from .contas import SESSAO_CONTA, e_dono
from .models import (Agente, Cliente, Configuracao, Conta, Equipamento, Licenca, LicencaEmitida, Pagamento,
                     PerfilUsuario)

BASE = "monitor/plataforma/base.html"


def dono(view):
    @wraps(view)
    @login_required
    def wrapper(request, *args, **kwargs):
        if not e_dono(request.user):
            raise Http404  # nem revela que a página existe
        return view(request, *args, **kwargs)
    return wrapper


# ---------------------------------------------------------------- números de cada conta
def _resumo_contas(contas):
    """Clientes, equipamentos, licenças, agentes e instalações pendentes por conta,
    com poucas consultas para o painel não pesar com muitas contas."""
    ids = [c.pk for c in contas]
    r = defaultdict(lambda: {"clientes": 0, "equipamentos": 0, "liberados": 0, "agentes": 0, "online": 0,
                             "desatualizados": 0, "pendentes": 0, "sem_contato": 0})
    for cid, n in (Cliente.objects.filter(conta__in=ids, ativo=True).values("conta")
                   .annotate(n=Count("id")).values_list("conta", "n")):
        r[cid]["clientes"] = n
    for cid, n in (Equipamento.objects.filter(cliente__conta__in=ids, ativo=True, cliente__ativo=True)
                   .values("cliente__conta").annotate(n=Count("id")).values_list("cliente__conta", "n")):
        r[cid]["equipamentos"] = n
    for cid, n in (licenca.Licenca.objects.filter(Q(validade__isnull=True) | Q(validade__gte=timezone.localdate()),
                                                  conta__in=ids)
                   .values("conta").annotate(n=Sum("clientes")).values_list("conta", "n")):
        r[cid]["liberados"] = n or 0
    disponivel = atualizacao.versao_tupla(Configuracao.atual().agente_versao)
    clientes_com_contato = set()
    for a in Agente.objects.filter(cliente__conta__in=ids, ativo=True, cliente__ativo=True).select_related("cliente"):
        x = r[a.cliente.conta_id]
        x["agentes"] += 1
        if a.online:
            x["online"] += 1
        elif a.ultimo_contato:
            x["sem_contato"] += 1
        if a.ultimo_contato:
            clientes_com_contato.add(a.cliente_id)
        if disponivel and a.versao and atualizacao.versao_tupla(a.versao) < disponivel:
            x["desatualizados"] += 1
    for cid, cli in Cliente.objects.filter(conta__in=ids, ativo=True).values_list("conta", "pk"):
        if cli not in clientes_com_contato:
            r[cid]["pendentes"] += 1
    return r


@dono
def painel(request):
    contas = list(Conta.objects.all())
    resumo = _resumo_contas(contas)
    linhas = []
    for c in contas:
        x = resumo[c.pk]
        situacao, texto = c.pagamento
        limite = x["liberados"] or licenca.DEMO_CLIENTES
        linhas.append({"conta": c, **x, "limite": limite, "demo": not x["liberados"],
                       "pagamento": situacao, "pagamento_texto": texto,
                       "nova": c.criada_em >= timezone.now() - timedelta(days=7),
                       "cheio": x["clientes"] >= limite})
    # Atrasadas e suspensas primeiro: é o que pede ação.
    ordem = {"atrasada": 0, "vence_logo": 1, "em_dia": 2, "sem_cobranca": 3}
    linhas.sort(key=lambda l: (not l["conta"].principal, ordem[l["pagamento"]], l["conta"].nome.lower()))
    config = Configuracao.atual()
    return render(request, "monitor/plataforma/painel.html", {
        "aba": "contas", "linhas": linhas, "config": config,
        "kpis": {
            "contas": sum(1 for c in contas if c.ativa and not c.principal),
            "novas_site": sum(1 for l in linhas if l["nova"] and l["conta"].origem == "site"),
            "clientes": sum(l["clientes"] for l in linhas),
            "equipamentos": sum(l["equipamentos"] for l in linhas),
            "atrasadas": sum(1 for l in linhas if l["pagamento"] == "atrasada"),
            "desatualizados": sum(l["desatualizados"] for l in linhas),
            "pendentes": sum(l["pendentes"] for l in linhas),
        },
    })


# ---------------------------------------------------------------- cadastro da conta
class ContaForm(forms.ModelForm):
    usuario = forms.CharField(label="Login do administrador", max_length=150, required=False,
                              help_text="Primeiro usuário da conta. Ele cadastra os clientes e os outros usuários.")
    senha = forms.CharField(label="Senha", required=False, strip=False,
                            widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    clientes = forms.IntegerField(label="Clientes liberados", min_value=0, required=False, initial=0,
                                  help_text="Licença inicial. 0 = demonstração (1 cliente e 3 equipamentos).")

    class Meta:
        model = Conta
        fields = ["nome", "responsavel", "documento", "email", "telefone", "cidade", "mensalidade",
                  "dia_vencimento", "pago_ate", "suspensa", "ativa", "observacoes"]
        widgets = {"observacoes": forms.Textarea(attrs={"rows": 3}),
                   "pago_ate": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        novo = not self.instance.pk
        self.fields["usuario"].required = novo
        self.fields["senha"].required = novo
        self.fields["dia_vencimento"].widget.attrs.update({"min": 1, "max": 31})
        if not novo:
            for campo in ("usuario", "senha", "clientes"):
                del self.fields[campo]
        if self.instance.principal:
            for campo in ("mensalidade", "dia_vencimento", "pago_ate", "suspensa", "ativa"):
                self.fields.pop(campo, None)

    def clean_dia_vencimento(self):
        dia = self.cleaned_data.get("dia_vencimento")
        if dia is not None and not 1 <= dia <= 31:
            raise forms.ValidationError("Dia entre 1 e 31.")
        return dia

    def clean_usuario(self):
        login = (self.cleaned_data.get("usuario") or "").strip()
        if login and User.objects.filter(username__iexact=login).exists():
            raise forms.ValidationError("Já existe um usuário com este login.")
        return login

    def clean(self):
        dados = super().clean()
        if dados.get("senha"):
            try:
                validate_password(dados["senha"], User(username=dados.get("usuario") or ""))
            except forms.ValidationError as erro:
                self.add_error("senha", erro)
        return dados


SECOES_CONTA = [
    ("Empresa", ["nome", "documento", "cidade", "observacoes"], "", ""),
    ("Contato", ["responsavel", "email", "telefone"], "", ""),
    ("Mensalidade", ["mensalidade", "dia_vencimento", "pago_ate", "suspensa", "ativa"], "",
     "Conta suspensa: o monitoramento continua, mas ela não cadastra nada novo até regularizar."),
    ("Acesso", ["usuario", "senha", "clientes"], "", ""),
]


@dono
def conta_form(request, pk=None):
    obj = get_object_or_404(Conta, pk=pk) if pk else None
    form = ContaForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            conta = form.save()
            if not obj:
                admin = User.objects.create_user(form.cleaned_data["usuario"], password=form.cleaned_data["senha"],
                                                 email=conta.email, is_staff=True)
                PerfilUsuario.objects.create(usuario=admin, conta=conta)
                if form.cleaned_data.get("clientes"):
                    licenca.liberar(conta, form.cleaned_data["clientes"], usuario=request.user.get_username())
        messages.success(request, f"Conta “{conta}” {'salva' if obj else 'criada'}.")
        return redirect("plat_conta", pk=conta.pk)
    secoes = [s for s in SECOES_CONTA if any(n in form.fields for n in s[1])]
    secoes = [(t, [n for n in nomes if n in form.fields], c, nota) for t, nomes, c, nota in secoes]
    return render(request, "monitor/cadastros/form.html", {
        "base": BASE, "aba": "contas", "form": form, "objeto": obj,
        "titulo": obj.nome if obj else "Nova conta",
        "subtitulo": f"Código {obj.codigo}" if obj else "Empresa que vai usar a plataforma para monitorar os clientes dela.",
        "secoes": _secoes(form, secoes),
        "voltar": reverse("plat_conta", args=[obj.pk]) if obj else reverse("plataforma"),
        "rotulo_voltar": f"Voltar para {obj.nome}" if obj else "Voltar para as contas",
        "rotulo_salvar": "Salvar" if obj else "Criar conta",
    })


def _decimal(texto):
    try:
        return Decimal((texto or "").replace("R$", "").replace(".", "").replace(",", ".").strip())
    except InvalidOperation:
        raise ValueError("valor")


def _mais_um_mes(d):
    ano, mes = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    for dia in (d.day, 30, 29, 28):
        try:
            return date(ano, mes, dia)
        except ValueError:
            continue


@dono
def conta_detalhe(request, pk):
    conta = get_object_or_404(Conta, pk=pk)
    usuario = request.user.get_username()
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "liberar":
                validade = request.POST.get("validade") or None
                lic = licenca.liberar(conta, int(request.POST.get("clientes") or 0),
                                      date.fromisoformat(validade) if validade else None, usuario=usuario)
                messages.success(request, f"{_qtd(lic.clientes, 'cliente liberado', 'clientes liberados')} "
                                          f"para {conta} (licença {lic.codigo}).")
            elif acao == "ativar_chave":
                lic = licenca.ativar(request.POST.get("chave", ""), conta, usuario)
                messages.success(request, f"Licença {lic.codigo} ativada em {conta}.")
            elif acao == "remover_licenca":
                lic = Licenca.objects.filter(pk=request.POST.get("licenca"), conta=conta).first()
                if lic:
                    lic.delete()
                    messages.warning(request, f"Licença {lic.codigo} removida de {conta}.")
            elif acao == "pagamento":
                pago_em = date.fromisoformat(request.POST.get("pago_em") or timezone.localdate().isoformat())
                ate = date.fromisoformat(request.POST["referente_ate"])
                pag = Pagamento.objects.create(conta=conta, valor=_decimal(request.POST.get("valor")), pago_em=pago_em,
                                               referente_ate=ate, observacao=request.POST.get("observacao", "")[:200],
                                               registrado_por=usuario)
                if not conta.pago_ate or ate > conta.pago_ate:
                    conta.pago_ate = ate
                    conta.save(update_fields=["pago_ate"])
                messages.success(request, f"Pagamento de R$ {pag.valor} registrado: mensalidade em dia até "
                                          f"{conta.pago_ate:%d/%m/%Y}.")
            elif acao == "excluir_pagamento":
                pag = Pagamento.objects.filter(pk=request.POST.get("pagamento"), conta=conta).first()
                if pag:
                    pag.delete()
                    ultimo = conta.pagamentos.order_by("-referente_ate").first()
                    conta.pago_ate = ultimo.referente_ate if ultimo else None
                    conta.save(update_fields=["pago_ate"])
                    messages.warning(request, "Pagamento excluído.")
            elif acao == "suspender":
                conta.suspensa = not conta.suspensa
                conta.save(update_fields=["suspensa"])
                messages.warning(request, f"Conta {conta} {'suspensa' if conta.suspensa else 'reativada'}.")
        except licenca.LicencaInvalida as exc:
            messages.error(request, str(exc))
        except (ValueError, KeyError):
            messages.error(request, "Confira os valores informados.")
        return redirect("plat_conta", pk=conta.pk)

    s = licenca.situacao(conta)
    hoje = timezone.localdate()
    clientes = list(Cliente.objects.filter(conta=conta).annotate(
        n_equip=Count("equipamentos", filter=Q(equipamentos__ativo=True), distinct=True),
        n_cadastrados=Count("equipamentos", distinct=True)).prefetch_related("agentes").order_by("nome"))
    sem_detalhe = Equipamento.objects.filter(cliente__conta=conta, ativo=True, ultimo_check__isnull=True)
    nunca_testados = dict(sem_detalhe.values("cliente").annotate(n=Count("id")).values_list("cliente", "n"))
    linhas, proximas = [], []
    for c in clientes:
        agentes = [a for a in c.agentes.all() if a.ativo]
        contato = [a for a in agentes if a.ultimo_contato]
        if not agentes:
            estado = ("desconhecido", "Sem agente")
        elif not contato:
            estado = ("desconhecido", "Agente ainda não instalado")
        elif any(a.online for a in agentes):
            estado = ("online", "Comunicando")
        else:
            estado = ("offline", "Agente sem contato")
        item = {"cliente": c, "estado": estado, "agentes": agentes,
                "versoes": sorted({a.versao for a in contato if a.versao}),
                "nunca_testados": nunca_testados.get(c.pk, 0)}
        linhas.append(item)
        if c.ativo and (not contato or (c.instalacao_prevista and c.instalacao_prevista >= hoje)):
            proximas.append(item)
    proximas.sort(key=lambda i: (i["cliente"].instalacao_prevista or date.max, i["cliente"].nome))
    base_pag = conta.pago_ate if conta.pago_ate and conta.pago_ate >= hoje else hoje
    return render(request, "monitor/plataforma/conta.html", {
        "aba": "contas", "conta": conta, "s": s, "licencas": conta.licencas.all(),
        "pagamentos": conta.pagamentos.all()[:24], "clientes": linhas, "proximas": proximas,
        "usuarios": usuarios_da_conta(conta).order_by("username"),
        "pagamento": conta.pagamento, "hoje": hoje, "proximo_venc": _mais_um_mes(base_pag),
    })


@require_POST
@dono
def entrar_conta(request, pk):
    conta = get_object_or_404(Conta, pk=pk)
    if conta.principal:
        request.session.pop(SESSAO_CONTA, None)
    else:
        request.session[SESSAO_CONTA] = conta.pk
    return redirect(request.POST.get("ir") if request.POST.get("ir") in ("cad_clientes", "agentes") else "dashboard")


def _so_letras(codigo):
    return "".join(ch for ch in (codigo or "").upper() if ch.isalnum())


@require_POST
@dono
def acessar(request):
    """"Acessar plataforma": entra na conta do cliente pelo ID (código da conta)."""
    procurado = _so_letras(request.POST.get("codigo"))
    conta = next((c for c in Conta.objects.only("pk", "codigo", "principal", "nome")
                  if procurado and _so_letras(c.codigo) == procurado), None)
    if not conta:
        messages.error(request, f"Nenhuma conta com o ID “{request.POST.get('codigo', '').strip()}”. "
                                "Confira o ID na lista abaixo.")
        return redirect("plataforma")
    if conta.principal:
        request.session.pop(SESSAO_CONTA, None)
    else:
        request.session[SESSAO_CONTA] = conta.pk
    return redirect("dashboard")


@require_POST
@dono
def minha_plataforma(request):
    """"Acessar minha plataforma": sai da conta de cliente e abre o monitoramento do dono."""
    request.session.pop(SESSAO_CONTA, None)
    return redirect("dashboard")


@require_POST
@login_required
def voltar_conta(request):
    request.session.pop(SESSAO_CONTA, None)
    return redirect("plataforma" if e_dono(request.user) else "dashboard")


# ---------------------------------------------------------------- agente e atualizações
@dono
def agente(request):
    config = Configuracao.atual()
    if request.method == "POST":
        acao = request.POST.get("acao")
        if acao == "publicar":
            arquivo = request.FILES.get("exe")
            if not arquivo or arquivo.size > INSTALADOR_MAX:
                messages.error(request, "Escolha o E-Monitor-Agente-Instalador.exe (até 80 MB).")
                return redirect("plat_agente")
            dados = arquivo.read()
            try:
                if dados[:2] != b"MZ" or MARCADOR_CONFIG in dados:
                    raise atualizacao.AssinaturaInvalida(
                        "Esse arquivo não é o instalador gerado pelo gerar_instalador.bat.")
                exe, info = atualizacao.separar(dados)
            except atualizacao.AssinaturaInvalida as exc:
                messages.error(request, str(exc))
            else:
                atualizacao.publicar(exe, info, cadastros.caminho_instalador_exe())
                messages.success(request, f"Agente {info['versao']} publicado. O link “Instalador” de cada agente já "
                                          "baixa esta versão" + (", e os agentes 1.0.16 ou mais novos se atualizam "
                                          "sozinhos nos próximos minutos." if config.atualizacao_automatica else "."))
        elif acao == "automatica":
            Configuracao.objects.filter(pk=config.pk).update(
                atualizacao_automatica=request.POST.get("ligar") == "1")
            messages.success(request, "Atualização automática " + (
                "ligada." if request.POST.get("ligar") == "1" else "desligada: atualize agente por agente."))
        elif acao == "atualizar":
            ids = request.POST.getlist("agente")
            n = _pedir_atualizacao(Agente.objects.filter(pk__in=ids), config)
            messages.success(request, f"Atualização pedida para {_qtd(n, 'agente', 'agentes')}." if n else
                             "Nenhum agente precisava (ou podia) ser atualizado.")
        elif acao == "atualizar_todos":
            n = _pedir_atualizacao(Agente.objects.filter(ativo=True), config)
            messages.success(request, f"Atualização pedida para {_qtd(n, 'agente', 'agentes')}." if n else
                             "Nenhum agente precisava (ou podia) ser atualizado.")
        return redirect("plat_agente")

    disponivel = atualizacao.versao_tupla(config.agente_versao)
    agentes = []
    for a in (Agente.objects.filter(ativo=True, cliente__ativo=True)
              .select_related("cliente", "cliente__conta").order_by("cliente__conta__nome", "cliente__nome")):
        v = atualizacao.versao_tupla(a.versao)
        agentes.append({"a": a, "online": a.online,
                        "desatualizado": bool(disponivel and v and v < disponivel),
                        "sozinho": bool(v) and v >= atualizacao.VERSAO_AUTOATUALIZA,
                        "nunca": not a.ultimo_contato})
    versoes = defaultdict(int)
    for x in agentes:
        versoes[x["a"].versao or "nunca conectou"] += 1
    return render(request, "monitor/plataforma/agente.html", {
        "aba": "agente", "config": config, "instalador": info_instalador(), "agentes": agentes,
        "versoes": sorted(versoes.items(), key=lambda kv: atualizacao.versao_tupla(kv[0]), reverse=True),
        "desatualizados": sum(1 for x in agentes if x["desatualizado"]),
        "manuais": sum(1 for x in agentes if x["desatualizado"] and not x["sozinho"]),
        "enviado_em": _data(config.agente_enviado_em),
    })


def _pedir_atualizacao(qs, config):
    """Põe o comando "atualizar" nos agentes desatualizados que sabem se atualizar."""
    disponivel = atualizacao.versao_tupla(config.agente_versao)
    if not disponivel:
        return 0
    ids = [a.pk for a in qs if atualizacao.VERSAO_AUTOATUALIZA <= atualizacao.versao_tupla(a.versao) < disponivel]
    return Agente.objects.filter(pk__in=ids, comando="").update(
        comando=Agente.Comando.ATUALIZAR, comando_pedido_em=timezone.now(), comando_pedido_por="plataforma")


# ---------------------------------------------------------------- gerador de licenças
@dono
def gerador_licencas(request):
    gerada = None
    if request.method == "POST":
        try:
            validade = request.POST.get("validade") or None
            validade = date.fromisoformat(validade) if validade else None
            if validade and validade < timezone.localdate():
                raise licenca.LicencaInvalida("A validade não pode estar no passado.")
            procurado = _so_letras(request.POST.get("instalacao"))
            conta = next((c for c in Conta.objects.only("pk", "codigo", "nome")
                          if procurado and _so_letras(c.codigo) == procurado), None)
            if conta:
                # Conta desta plataforma: ativa direto, sem chave (não precisa da chave privada).
                lic = licenca.liberar(conta, int(request.POST.get("clientes") or 0), validade,
                                      request.POST.get("titular", "").strip(), request.user.get_username())
                messages.success(request, f"{_qtd(lic.clientes, 'cliente liberado', 'clientes liberados')} na conta "
                                          f"{conta.nome} (licença {lic.codigo}). Já está valendo, sem chave para colar.")
                return redirect("gerador_licencas")
            gerada = licenca.emitir(request.POST.get("instalacao", ""),
                                    int(request.POST.get("clientes") or 0),
                                    request.POST.get("titular", ""), validade, request.user.get_username())
        except ValueError:
            messages.error(request, "Confira a quantidade de clientes e a validade.")
        except licenca.LicencaInvalida as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Licença {gerada.codigo} gerada: {_qtd(gerada.clientes, 'cliente', 'clientes')} "
                                      f"para o código {gerada.instalacao}.")
    contas = list(Conta.objects.order_by("-principal", "nome"))
    return render(request, "monitor/cadastros/gerador_licencas.html", {
        "base": BASE, "aba": "gerador", "gerada": gerada, "contas": contas,
        "conta_gerada": next((c for c in contas if gerada and c.codigo == gerada.instalacao), None),
        "problema_chave": licenca.chave_privada_ok(),
        "dados": request.POST if request.method == "POST" and not gerada else {},
        "emitidas": LicencaEmitida.objects.all()[:200],
    })
