from fastapi import BackgroundTasks
class Mailer:
    def send(self, recipient): print('urgent', recipient)
class Mock:
    def send(self, recipient): pass
def signup(queue: BackgroundTasks, email: str, mail: Mailer):
    queue.add_task(mail.send, email)
def preview(queue: BackgroundTasks, email: str, mail: Mock):
    queue.add_task(mail.send, email)
