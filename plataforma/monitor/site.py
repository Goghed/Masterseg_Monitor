"""Página inicial pública e cadastro da versão grátis.

Quem se cadastra ganha uma conta própria em demonstração (1 cliente e até 3
equipamentos, sem prazo). O dono vê a conta nova no painel da Plataforma, marcada
como "cadastro pelo site", e libera licenças quando o cliente comprar.
"""
import logging
import re

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import licenca
from .models import Conta, PerfilUsuario, conta_principal

log = logging.getLogger("monitor")

LIMITE_POR_IP_HORA = 3
LIMITE_POR_DIA = 30


def _contexto_site():
    cfg = settings.MONITOR
    whats = re.sub(r"\D", "", cfg.get("CONTATO_WHATSAPP") or conta_principal().telefone or "")
    if whats and len(whats) <= 11:
        whats = "55" + whats  # número brasileiro sem o código do país
    return {"cadastro_aberto": cfg.get("CADASTRO_ABERTO", True), "whatsapp": whats,
            "demo_clientes": licenca.DEMO_CLIENTES, "demo_equip": licenca.DEMO_EQUIPAMENTOS}


def inicio(request):
    """Mostrada em "/" para quem não está logado."""
    return render(request, "monitor/site/inicio.html", _contexto_site())


class CadastroForm(forms.Form):
    empresa = forms.CharField(label="Empresa", max_length=150,
                              widget=forms.TextInput(attrs={"autocomplete": "organization"}))
    responsavel = forms.CharField(label="Seu nome", max_length=100,
                                  widget=forms.TextInput(attrs={"autocomplete": "name"}))
    email = forms.EmailField(label="E-mail", widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    telefone = forms.CharField(label="WhatsApp", max_length=30,
                               widget=forms.TextInput(attrs={"autocomplete": "tel", "inputmode": "tel",
                                                             "placeholder": "(11) 99999-9999"}))
    cidade = forms.CharField(label="Cidade", max_length=80, required=False)
    usuario = forms.CharField(label="Login para entrar", max_length=150,
                              widget=forms.TextInput(attrs={"autocomplete": "username", "autocapitalize": "none"}))
    senha = forms.CharField(label="Senha", strip=False,
                            widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    senha2 = forms.CharField(label="Repita a senha", strip=False,
                             widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))
    # Campo escondido: gente não preenche, robô sim.
    site = forms.CharField(required=False, widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}))

    def clean_usuario(self):
        login_ = self.cleaned_data["usuario"].strip()
        if not re.fullmatch(r"[\w.@+-]+", login_):
            raise forms.ValidationError("Use só letras, números e . @ + - _ (sem espaços).")
        if User.objects.filter(username__iexact=login_).exists():
            raise forms.ValidationError("Este login já está em uso. Escolha outro.")
        return login_

    def clean_telefone(self):
        tel = self.cleaned_data["telefone"].strip()
        if len(re.sub(r"\D", "", tel)) < 10:
            raise forms.ValidationError("Informe o WhatsApp com DDD.")
        return tel

    def clean(self):
        dados = super().clean()
        if dados.get("senha") and dados.get("senha2") and dados["senha"] != dados["senha2"]:
            self.add_error("senha2", "As senhas não são iguais.")
        elif dados.get("senha"):
            try:
                validate_password(dados["senha"], User(username=dados.get("usuario") or "",
                                                       email=dados.get("email") or ""))
            except forms.ValidationError as erro:
                self.add_error("senha", erro)
        return dados


def _ip(request):
    encaminhado = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return (encaminhado.split(",")[0].strip() if encaminhado else request.META.get("REMOTE_ADDR")) or "?"


def _excedeu_limite(request):
    hoje = timezone.localdate()
    if Conta.objects.filter(origem="site", criada_em__date=hoje).count() >= LIMITE_POR_DIA:
        return True
    return cache.get(f"cadastro-ip:{_ip(request)}", 0) >= LIMITE_POR_IP_HORA


class Entrar(LoginView):
    """Login. O dono cai na lista de contas; os outros, no monitoramento."""
    template_name = "monitor/login.html"

    def get_success_url(self):
        destino = self.get_redirect_url()
        if destino:
            return destino
        from .contas import e_dono
        return reverse("plataforma") if e_dono(self.request.user) else reverse("dashboard")


@require_http_methods(["GET", "POST"])
def criar_conta(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    ctx = _contexto_site()
    if not ctx["cadastro_aberto"]:
        return render(request, "monitor/site/criar_conta.html", {**ctx, "form": None})
    form = CadastroForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data.get("site"):
            return redirect("dashboard")  # robô: finge que deu certo e não cria nada
        if _excedeu_limite(request):
            form.add_error(None, "Muitos cadastros em pouco tempo. Tente de novo mais tarde "
                                 "ou fale com a gente pelo WhatsApp.")
        else:
            d = form.cleaned_data
            with transaction.atomic():
                conta = Conta.objects.create(
                    nome=d["empresa"], responsavel=d["responsavel"], email=d["email"], telefone=d["telefone"],
                    cidade=d.get("cidade", ""), origem="site",
                    observacoes=f"Cadastro pela página inicial em {timezone.localtime():%d/%m/%Y %H:%M}.")
                usuario = User.objects.create_user(d["usuario"], password=d["senha"], email=d["email"],
                                                   first_name=d["responsavel"][:150], is_staff=True)
                PerfilUsuario.objects.create(usuario=usuario, conta=conta)
            chave = f"cadastro-ip:{_ip(request)}"
            cache.set(chave, cache.get(chave, 0) + 1, 3600)
            _avisar_dono(conta)
            login(request, usuario, backend="django.contrib.auth.backends.ModelBackend")
            messages.success(request, f"Bem-vindo ao E-Monitor, {d['responsavel'].split()[0]}! Sua conta grátis "
                                      f"monitora {licenca.DEMO_CLIENTES} cliente e até {licenca.DEMO_EQUIPAMENTOS} "
                                      "equipamentos. Comece cadastrando o cliente e depois baixe o agente.")
            return redirect("cadastros")
    return render(request, "monitor/site/criar_conta.html", {**ctx, "form": form})


def _avisar_dono(conta):
    """Avisa no Telegram da conta principal (se configurado) que entrou um cadastro novo."""
    from . import telegram
    principal = conta_principal()
    if not principal.telegram_pronto:
        return
    e = telegram._e
    texto = (f"🆕 <b>Nova conta grátis</b>\n<b>{e(conta.nome)}</b>"
             + (f" · {e(conta.cidade)}" if conta.cidade else "")
             + f"\n{e(conta.responsavel)} · {e(conta.telefone)}\n{e(conta.email)}")
    if principal.telegram_site:
        texto += f'\n<a href="{e(principal.telegram_site.rstrip("/"))}/plataforma/contas/{conta.pk}/">Ver na Plataforma</a>'
    try:
        telegram.enviar(principal, texto)
    except telegram.ErroTelegram as exc:
        log.warning("Telegram: aviso de conta nova não enviado (%s)", exc)
    except Exception:  # noqa: BLE001 — o cadastro nunca pode falhar por causa do aviso
        log.exception("Falha ao avisar conta nova")
