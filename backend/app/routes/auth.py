from fastapi import APIRouter, BackgroundTasks, Cookie, Response

from app.config import get_settings
from app.deps import CurrentUser, DbSession, OptionalUser
from app.schemas import (
    DeleteAccountRequest,
    DeleteAccountResponse,
    ExportDataResponse,
    ForgotPasswordRequest,
    ForgotPasswordResponse,
    LoginRequest,
    LoginResponse,
    LogoutRequest,
    LogoutResponse,
    RegisterRequest,
    RegisterResponse,
    ReminderPreferences,
    ReminderUnsubscribe,
    ResendVerificationRequest,
    ResendVerificationResponse,
    ResetPasswordRequest,
    ResetPasswordResponse,
    SessionResponse,
    VerifyEmailRequest,
    VerifyEmailResponse,
)
from app.services import auth_service, email_service, reminder_service
from app.services.auth_service import VerificationEmail

router = APIRouter()


def _clear_session_cookie(response: Response) -> None:
    """Esborra la cookie de sessió, també la que s'hagués creat amb `Path=/`."""
    settings = get_settings()
    for path in {settings.cookie_path, "/"}:
        response.delete_cookie(
            key=settings.cookie_name,
            path=path,
            secure=settings.cookie_secure,
            httponly=True,
            samesite=settings.cookie_samesite,
        )


def _send_in_background(
    background_tasks: BackgroundTasks, verification_email: VerificationEmail | None
) -> None:
    """Programa l'enviament després de respondre, perquè SMTP no alenteixi la petició."""
    if verification_email is not None:
        background_tasks.add_task(
            email_service.send_verification_email,
            verification_email.email,
            verification_email.token,
        )


@router.post("/auth/register", response_model_exclude_none=True)
def register(
    payload: RegisterRequest, db: DbSession, background_tasks: BackgroundTasks
) -> RegisterResponse:
    """Alta d'usuari amb email, contrasenya i consentiment explícit."""
    response, verification_email = auth_service.register_user(db, payload)
    _send_in_background(background_tasks, verification_email)
    return response


@router.post("/auth/verify")
def verify(payload: VerifyEmailRequest, db: DbSession) -> VerifyEmailResponse:
    """Verificació de correu a partir d'un token signat."""
    return auth_service.verify_email(db, payload)


@router.post("/auth/resend-verification")
def resend_verification(
    payload: ResendVerificationRequest, db: DbSession, background_tasks: BackgroundTasks
) -> ResendVerificationResponse:
    """Reenvia el correu de verificació. Respon igual tant si el compte existeix com si no."""
    _send_in_background(background_tasks, auth_service.request_verification_resend(db, payload))
    return ResendVerificationResponse(
        resend_cooldown_seconds=get_settings().verification_resend_cooldown_seconds
    )


@router.post("/auth/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest, db: DbSession, background_tasks: BackgroundTasks
) -> ForgotPasswordResponse:
    """Envia l'enllaç per triar una contrasenya nova. Respon igual existeixi o no el compte."""
    reset_email = auth_service.request_password_reset(db, payload)
    if reset_email is not None:
        background_tasks.add_task(
            email_service.send_password_reset_email, reset_email.email, reset_email.token
        )
    return ForgotPasswordResponse(
        resend_cooldown_seconds=get_settings().password_reset_cooldown_seconds
    )


@router.post("/auth/reset-password")
def reset_password(payload: ResetPasswordRequest, db: DbSession) -> ResetPasswordResponse:
    """Canvia la contrasenya amb el token de l'enllaç i tanca totes les sessions."""
    return auth_service.reset_password(db, payload)


@router.post("/auth/login")
def login(payload: LoginRequest, response: Response, db: DbSession) -> LoginResponse:
    """Autenticació d'usuari amb email i contrasenya. Retorna cookie de sessió."""
    _, raw_token = auth_service.login_user(db, payload)

    settings = get_settings()
    if settings.cookie_path != "/":
        # Una cookie antiga amb `Path=/` continuaria enviant-se a tot el domini.
        response.delete_cookie(
            key=settings.cookie_name,
            secure=settings.cookie_secure,
            httponly=True,
            samesite=settings.cookie_samesite,
        )
    response.set_cookie(
        key=settings.cookie_name,
        value=raw_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=settings.cookie_max_age,
        path=settings.cookie_path,
    )

    return LoginResponse(status="logged_in")


@router.get("/auth/session")
def get_session(current_user: OptionalUser) -> SessionResponse:
    """Indica si la cookie rebuda correspon a una sessió activa.

    El client ho consulta en carregar la pàgina per saber si ha de demanar les
    credencials. Respon 200 encara que no hi hagi sessió, de manera que un 401
    sempre vol dir que la sessió s'ha perdut i no que mai n'hi hagi hagut cap.
    """
    if current_user is None:
        return SessionResponse(authenticated=False)

    return SessionResponse(
        authenticated=True,
        email=current_user.email,
        email_verified=current_user.email_verified_at is not None,
        qualified=current_user.qualified_at is not None,
        is_admin=current_user.is_admin,
    )


@router.post("/auth/logout")
def logout(
    response: Response,
    db: DbSession,
    session_token: str | None = Cookie(default=None, alias=get_settings().cookie_name),
) -> LogoutResponse:
    """Tanca la sessió de l'usuari revocant el token."""
    if session_token is not None:
        auth_service.logout_user(db, LogoutRequest(token=session_token))

    _clear_session_cookie(response)

    return LogoutResponse(status="logged_out")


@router.post("/auth/delete-account")
def delete_account(
    payload: DeleteAccountRequest,
    response: Response,
    current_user: CurrentUser,
    db: DbSession,
) -> DeleteAccountResponse:
    """Dona de baixa el compte anonimitzant dades personals."""
    result = auth_service.delete_account(db, current_user, payload.current_password)
    _clear_session_cookie(response)
    return result


@router.get("/auth/export")
def export_data(response: Response, current_user: CurrentUser, db: DbSession) -> ExportDataResponse:
    """Exporta les dades personals, els vots i les omissions de l'usuari autenticat."""
    # Contenen dades personals: ni el navegador ni els intermediaris les han de desar.
    response.headers["Cache-Control"] = "no-store"
    return auth_service.export_user_data(db, current_user)


@router.get("/auth/reminders")
def preferences(user: CurrentUser) -> ReminderPreferences:
    return ReminderPreferences(enabled=user.reminder_enabled)


@router.put("/auth/reminders")
def save_preferences(
    payload: ReminderPreferences, user: CurrentUser, db: DbSession
) -> ReminderPreferences:
    reminder_service.set_preferences(db, user, payload.enabled)
    return payload


@router.post("/auth/reminders/unsubscribe")
def unsubscribe(payload: ReminderUnsubscribe, db: DbSession) -> dict[str, str]:
    reminder_service.unsubscribe(db, payload.token)
    return {"status": "unsubscribed"}


@router.post("/auth/reminders/invitation")
def reminder_invitation(user: CurrentUser, db: DbSession) -> dict[str, bool]:
    """Indica si correspon mostrar la invitació i en registra la data."""
    return {"show": reminder_service.claim_invitation(db, user)}
