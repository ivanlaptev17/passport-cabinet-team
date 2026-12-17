# ФРОНТ

установка npm
```
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash
sudo apt install nodejs
source ~/.bashrc
nvm install --lts
nvm use --lts
nvm alias default 'lts/*'
```

проверка работоспособности
```node --version```
```npm --version```


переходите в папку frontend 
для установки зависимостей проекта
```npm install``` 


вот это важно. хз куда впихнуть, го сейчас
```npm install react-router-dom``` 

для запуска тестового сервера фронтэнда
переходите в отдельный терминал
```npm run dev```
запускаться будет не в контейнере докера! 


# БЭК
устанавливаете себе на комп
git, docker 
как установить смотрите сами

проверяете работоспособность этих модулей
`git --version`
`docker --version`
`docker compose version`


работа с проектом у каждого будет проходить локально но из одного гит репа
для получения проекта
`git clone`
`cp .env.example .env` 

далее просто pull новые данные или авто фетч делаете


запуск production-сборки (фронт: `http://<адрес-сервера>:8082`, API: `/api` на том же адресе, Swagger: `/docs`)
```sh
docker compose up --build -d
```

Frontend и API работают через один origin: браузер обращается к `/api`, а Nginx в контейнере фронтенда проксирует этот путь на backend внутри Docker-сети. Внутренний адрес backend в браузерный код не встраивается.
Порт `8000` (backend) и `8082` (frontend) опубликованы на сервере. При HTTPS reverse proxy направляйте домен на frontend `8082`; Nginx фронтенда проксирует `/api`, `/docs` и `/openapi.json` на backend. PostgreSQL и Redis доступны только контейнерам внутри Docker-сети.
Перед запуском заполните в `.env` SMTP-параметры и публичный HTTPS адрес сервиса (`https://alpha-hozmod.idte.ru/`). Для Gmail используется `smtp.gmail.com:587` с STARTTLS; `SMTP_FROM` и `SMTP_USER` — адрес почты, `SMTP_PASSWORD` — пароль приложения. Пароли храните только в `.env`, не добавляйте его в Git.

Документация API доступна на `http://<адрес-сервера>:8000/docs` или через HTTPS домен `/docs`.


если ловите ошибку чтобы посмотреть логи
`docker logs project_backend` 



# для создания/обновления бд
у каждого из вас есть личные sql файлы 
для добавления таблиц / тестовых данных
заходите в свой тестовый файл и прописываете в нём то, что хотите сделать create table / insert 

прописываете для инициализации скрипта обновления бд
`make db-init`

после этого вся схема и все предыдущие данные сбрасываются
и создаётся новая бд по тем файлам что вы отредактировали
