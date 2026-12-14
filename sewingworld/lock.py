from django.db import connection


class Lock:
    """
    PostgreSQL session-level advisory lock on hashtext(name), or on (hashtext(name), instance).

    It is tried on creation, without waiting: `locked` tells whether it was taken. A wait would run into the
    connection's lock_timeout and fail with an OperationalError, so a task that finds the lock taken retries later.
    """
    def __init__(self, name: str, instance: int | None = None):
        self.name = name

        # Only placeholders go into the SQL, the values are passed separately
        self.params = 'hashtext(%s)'
        self.values = [self.name]
        if instance is not None:
            self.params += ', %s'
            self.values.append(instance)

        with connection.cursor() as cursor:
            cursor.execute(f'SELECT pg_try_advisory_lock({self.params})', self.values)
            self.locked = cursor.fetchone()[0]

    def release(self):
        if self.locked:
            with connection.cursor() as cursor:
                cursor.execute(f'SELECT pg_advisory_unlock({self.params})', self.values)
            self.locked = False
