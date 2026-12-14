const form = document.querySelector("#account");
const guest = document.querySelector("#guest");
const profile = document.querySelector("#profile");
const email = document.querySelector("#email");
const password = document.querySelector("#password");
const statusMessage = document.querySelector("#status");
const controls = document.querySelectorAll("button");

const errors = {
  invalid_credentials: "Проверьте почту и пароль.",
  email_not_verified: "Подтвердите почту по ссылке из письма.",
  invalid_registration: "Укажите действующий адрес и пароль от 12 до 128 символов.",
  invalid_email: "Проверьте адрес электронной почты.",
  rate_limited: "Слишком много попыток. Попробуйте чуть позже.",
};

async function post(path, payload) {
  const response = await fetch(path, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(errors[result.error] || "Запрос не выполнен. Попробуйте позже.");
  }
  return result;
}

function showProfile(user) {
  document.querySelector("#profile-email").textContent = user ? user.email : "";
  guest.hidden = Boolean(user);
  profile.hidden = !user;
}

async function run(action) {
  controls.forEach(button => { button.disabled = true; });
  statusMessage.textContent = "";
  try {
    await action();
  } catch (error) {
    statusMessage.textContent = error instanceof TypeError
      ? "Сервис недоступен. Попробуйте ещё раз."
      : error.message;
  } finally {
    controls.forEach(button => { button.disabled = false; });
  }
}

form.addEventListener("submit", event => {
  event.preventDefault();
  const action = event.submitter?.value || "login";
  run(async () => {
    const result = await post(`/api/${action}`, {email: email.value, password: password.value});
    password.value = "";
    if (action === "register") {
      statusMessage.textContent = "Если адрес доступен для регистрации, мы отправим письмо. Подтвердите почту и вернитесь сюда для входа.";
    } else {
      showProfile(result);
    }
  });
});

document.querySelector("#resend").addEventListener("click", () => {
  if (!email.reportValidity()) return;
  run(async () => {
    await post("/api/email/resend", {email: email.value});
    statusMessage.textContent = "Если адрес ждёт подтверждения и письмо можно отправить повторно, оно придёт на почту.";
  });
});

document.querySelector("#logout").addEventListener("click", () => {
  run(async () => {
    await post("/api/logout", {});
    showProfile(null);
  });
});

run(async () => {
  const response = await fetch("/api/me");
  if (response.ok) showProfile(await response.json());
  else if (response.status !== 401) throw new Error("Сервис временно недоступен.");
});
