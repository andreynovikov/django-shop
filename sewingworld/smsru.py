from urllib.request import urlopen
from urllib.parse import urlencode


class Client(object):
    # sms/send's codes as https://sms.ru/api/send lists them (December 2026). Left out: the delivery statuses
    # (STATUS_STATUS), the codes of confirmation calls and callbacks, and the limits on the end user's IP, which
    # is never sent.
    SEND_STATUS = {
        100: "Запрос выполнен или сообщение находится в нашей очереди",
        200: "Неправильный api_id",
        201: "Не хватает средств на лицевом счету",
        202: "Неправильно указан номер телефона получателя, либо на него нет маршрута",
        203: "Нет текста сообщения",
        204: "Вы не подключили данного оператора на данном отправителе (а также запасном или отправителе по умолчанию). Подайте заявку через раздел Отправители.",
        205: "Сообщение слишком длинное (превышает 8 СМС)",
        206: "Будет превышен или уже превышен дневной лимит на отправку сообщений",
        207: "На этот номер нет маршрута для доставки сообщений",
        208: "Параметр time указан неправильно",
        209: "Вы добавили этот номер (или один из номеров) в стоп-лист",
        210: "Используется GET, где необходимо использовать POST",
        211: "Метод не найден",
        212: "Текст сообщения необходимо передать в кодировке UTF-8 (вы передали в другой кодировке)",
        213: "Указано более 5000 номеров в списке получателей",
        214: "Номер находится зарубежом (включена настройка \"Отправлять только на номера РФ\")",
        215: "Этот номер находится в стоп-листе SMS.RU (от получателя поступала жалоба на спам)",
        216: "В тексте сообщения содержится запрещенное слово",
        217: "В тексте сообщения содержится реклама кредита, но нет фразы \"Оцените свои финансовые возможности и риски\"",
        218: "В тексте сообщения есть короткая ссылка sms.ru, которая больше не действует (истёк срок её хранения) либо создана в другом аккаунте. Укажите в тексте обычную (полную) ссылку",
        220: "Сервис временно недоступен, попробуйте чуть позже",
        221: "Для работы с нашим сервисом, необходимо создать буквенного отправителя, соответствующего вашему сайту, названию юр. лица или товарному знаку",
        222: "В настройках данного оператора вы включили опцию \"отправлять только шаблонированные сообщения\", но данное сообщение не соответствует ни одному одобренному шаблону у данного оператора.",
        230: "Превышен общий лимит количества сообщений на этот номер в день",
        231: "Превышен лимит одинаковых сообщений на этот номер в минуту",
        232: "Превышен лимит одинаковых сообщений на этот номер в день",
        233: "Превышен лимит отправки повторных сообщений с кодом на этот номер за короткий промежуток времени (\"защита от мошенников\", можно отключить в разделе \"Настройки\")",
        300: "Неправильный token (возможно истек срок действия, либо ваш IP изменился)",
        301: "Неправильный api_id, либо логин/пароль",
        302: "Пользователь авторизован, но аккаунт не подтвержден (пользователь не ввел код, присланный в регистрационной смс)",
        500: "Ошибка на сервере. Повторите запрос.",
        503: "Превышен лимит: Слишком много сообщений в эту страну за короткий промежуток времени (можно настроить в ЛК).",
        509: "Превышен лимит: Слишком много сообщений с кодами авторизации за короткий промежуток времени (можно настроить в ЛК).",
        550: "Страна заблокирована в целях безопасности",
    }

    STATUS_STATUS = {
        -1: "Message not found",
        100: "Message is in the queue",
        101: "Message is on the way to the operator",
        102: "Message is on the way to the recipient",
        103: "Message delivered",
        104: "Message failed: out of time",
        105: "Message failed: cancelled by the operator",
        106: "Message failed: phone malfunction",
        107: "Message failed, reason unknown",
        108: "Message declined",
    }

    COST_STATUS = {
        100: "Success"
    }

    def __init__(self, key):
        self.config = {'key': key}  # each client its own: the main and the bonus key are different

    def _call(self, method, args):
        """Calls a remote method."""
        if not isinstance(args, dict):
            raise ValueError("Args must be a dictionary")
        args['api_id'] = self.config['key']
        args['from'] = 'SEWINGWORLD'

        url = "https://sms.ru/%s?%s" % (method, urlencode(args))
        res = urlopen(url, timeout=30).read().decode('utf-8')  # not to hold up the priority queue
        return res.strip().split('\n')

    def send(self, to, message, express=False, test=False):
        """Sends the message to the specified recipient. Returns a numeric
        status code, its text description and, if the message was successfully
        accepted, its reference number."""
        args = {"to": to, "text": message.encode("utf-8")}
        if "sender" in self.config:
            args["from"] = self.config["sender"]
        if express:
            args["express"] = "1"
        if test:
            args["test"] = "1"
        res = self._call("sms/send", args)
        if res[0] != "100":
            res.append(None)
        return {
            'code': int(res[0]),
            'descr': Client.SEND_STATUS.get(int(res[0]), "Unknown status"),
            'msg': res[1]
        }

    def status(self, msgid):
        """Returns message status."""
        res = self._call("sms/status", {"id": msgid})
        code = int(res[0])
        text = Client.STATUS_STATUS.get(code, "Unknown status")
        return code, text

    def cost(self, to, message):
        """Prints the cost of the message."""
        res = self._call("sms/cost", {"to": to, "text": message.encode("utf-8")})
        if res[0] != "100":
            res.extend([None, None])
        return int(res[0]), Client.COST_STATUS.get(int(res[0]), "Unknown status"), res[1], res[2]

    def balance(self):
        """Returns your current balance."""
        res = self._call("my/balance", {})
        if res[0] == "100":
            return float(res[1])
        raise Exception(res[0])

    def limit(self):
        """Returns the remaining message limit."""
        res = self._call("my/limit", {})
        if res[0] == "100":
            return int(res[1])
        raise Exception(res[0])
