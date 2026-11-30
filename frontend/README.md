# Frontend

React Admin панель управления отбором докладов, публичная страница открытых раундов и регистрация пользователя. React Admin предоставляет admin resources для раундов, заявок, групп и встроенную аутентификацию через `authProvider`; see [Authentication](https://marmelab.com/react-admin/Authentication.html) and [Custom Routes](https://marmelab.com/react-admin/CustomRoutes.html).

## Экраны

- `/public` — просмотр открытых раундов без входа.
- `/register` — регистрация email/пароль без кода проверки.
- `/login` — вход по email и паролю.
- Авторизованная панель — раунды, заявки и (только глобальному администратору) группы и права.

Права в меню лишь управляют навигацией; каждый вызов API независимо проверяет JWT и permission. Участник с правом рецензирования видит назначенные ему заявки. Группы управляют permission на уровне выпуска.

## Запуск и сборка

Полный режим: `docker compose up --build` из `microservices/`. Frontend публикуется на `http://localhost:5173`; nginx проксирует `/api/*` к сервису отбора и `/auth/*` к identity. Для локальной разработки нужны Node.js и npm: `npm ci && npm run dev`; Vite проксирует API на локальные порты `8000` и `8001`.
