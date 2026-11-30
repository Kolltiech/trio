"""Regression corpus for the secret detector (the reviewer's own generators, unmodified)."""
import random


def _build():
    random.seed(7)
    def rv(n=20, alpha="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"):
        return "".join(random.choice(alpha) for _ in range(n))
    names=["DB_PASSWORD","STRIPE_API_KEY","client_secret","SECRET_KEY","AUTH_TOKEN","githubToken","aws_secret_access_key","apiKey","db.password","private_key","MY_SERVICE_PWD","OPENAI_API_KEY","slack-bot-token","jwt_secret","ACCESS_KEY_ID","passwd"]
    pos=[]
    for n in names:
        v=rv(24); v2=rv(16)
        pos += [f'{n}={v}', f'{n} = "{v}"', f"{n}: {v}", f"export {n}='{v}'", f'  "{n}": "{v}",', f'{n} : "{v2}"', f'{n.lower()}="{v2}"']
    pos += [
     'postgres://admin:S3cretPassw0rd@db.example.com:5432/app',
     'redis://:hunter2hunter2@cache:6379/0',
     'mongodb+srv://user:p4ssw0rdXyz@cluster0.mongodb.net/test',
     'https://user:ghp_abc123@github.com/x/y',
     'Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345',
     'curl -H "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sig"',
     '-----BEGIN RSA PRIVATE KEY-----', '-----BEGIN OPENSSH PRIVATE KEY-----','-----BEGIN PRIVATE KEY-----',
     'AKIAIOSFODNN7EXAMPLE','ghp_'+rv(36),'github_pat_'+rv(30),'sk-'+rv(40),'sk_live_'+rv(24),'xoxb-1234567890-abcdefghij','AIza'+rv(35),
     'glpat-'+rv(20), 'npm_'+rv(36), 'SG.'+rv(22)+'.'+rv(43), 'hf_'+rv(34), 'AccountKey='+rv(44)+'==', 'ya29.'+rv(60),
     'password: "correct horse battery staple"',
     'TOKEN=abc123def456ghi789', 'api_key: "AbC123xyz"', 'secret = "Tr0ub4dor&3"',
     'SECRET_KEY = os.environ.get("X") or "django-insecure-abcdefghij0123456789"',
     'client_secret: 0123456789abcdef0123456789abcdef',
     'password=hunter2', 'pass: hunter2hunter2', 'DB_PASS=Summer2024!!', 'PGPASSWORD=Summer2024!! psql',
     'mysql -u root -pSummer2024!!',
     '[default]\naws_access_key_id = AKIAIOSFODNN7EXAMPLE\naws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
     'password: !!str Abcdef123456', 'token: "${{ secrets.X }}abc"',
     # assembled at run time so the file itself holds nothing a secret scanner would flag
     'webhook = "https://hooks.slack' + '.com/services/T00000000/B00000000/' + 'X' * 24 + '"',
     'DATABASE_URL=postgresql://u:pw12345678@h/db',
     'private_key = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7"',
     'Password:   MyP@ssw0rd123', 'API_KEY  =  "abcd1234efgh5678"',
     "const apiKey = 'AbCdEf0123456789';", 'let secret: String = "0123456789abcdef"',
     'val password = "Passw0rd!2024"', 'String password = "Passw0rd!2024";',
     'config.password = "hunter2hunter2"', 'self.token = "abcDEF0123456789xyz"',
     'headers = {"X-Api-Key": "abcdef0123456789abcdef"}', 'AUTH_TOKEN: Bearer abcdefghijklmnopqrstuv',
     'DB_PASSWORD="p@ss word long"',
    ]
    neg = [
     'password_field = get_input()','token_count = 0','def check_password(password, hash):','if not password:','self.api_key = api_key',
     'api_key = os.environ["API_KEY"]','secret = getenv("SECRET")','token: str','password: string','const token = useToken();',
     'print("enter your password:")','# set the password in .env','SECRET_KEY = os.environ.get("SECRET_KEY")','password = None','password = ""',
     'token = request.headers.get("X")','api_key = config.api_key','PASSWORD_MIN_LENGTH = 12','tokenizer = Tokenizer(vocab)','next_token = tokens[i]',
     'for token in tokens:','token_type: TokenType','secret_name = "db-credentials"','def get_token(self):','private_key_path = "/etc/keys/id"',
     'x = a + b','return sum(values) / len(values)','import os','class User(Base):','git commit -m "fix password reset"',
     'password_hash = bcrypt.hashpw(pw, salt)','Authorization: Bearer ${TOKEN}','curl -H "Authorization: Bearer $TOKEN" url',
     'https://example.com/path?x=1','postgres://localhost/db','postgres://user@localhost/db','http://localhost:8080/api','token = None',
     'TOKEN_EXPIRY = 3600','access_key = None','api_key: Optional[str] = None','secret: ${SECRET}','password: <your-password>',
     'password: changeme','"token": "{{token}}"','api_key = "YOUR_API_KEY"','password = input("pw")','tokens = text.split()',
     'sha = hashlib.sha256(data).hexdigest()','uuid = "123e4567-e89b-12d3-a456-426614174000"','color = "#ff00ff"',
     'for i in range(10): print(i)','def foo(): return 42','const x = {a: 1, b: 2};','SELECT * FROM users WHERE id = 1;',
     'The quick brown fox jumps over the lazy dog','README: install with pip install trio','version = "1.2.3"',
     'url = "https://github.com/Kolltiech/trio"','email = "a@b.com"','path = "/usr/local/bin/python3"','timeout = 30',
     'TOKEN_URL = "https://oauth.example.com/token"','secret_santa = ["alice", "bob"]','api_keys = []','passwords = {}',
     'if (token === undefined) return;','password_confirmation: required','token_len: 32','key = "name"',
     'hash = "5f4dcc3b5aa765d61d8327deb882cf99"','commit abcdef0123456789abcdef0123456789abcdef01','keyboard = "qwerty"',
     'monkey = Monkey()','secretary = Person()','ssh-rsa AAAAB3NzaC1yc2E user@host','Token bucket algorithm','rate limiter token: refill()',
     'passwordless login via magic links','const PASSWORD_REGEX = /^(?=.*[A-Z])(?=.*\\d).{8,}$/;',
    ]

    return pos, neg


POSITIVES, NEGATIVES = _build()

SECOND_BATCH = ['PASSWORD=correcthorsebatterystaple','password=my_secret_pass1','TOKEN=abc.def.ghi123xyz','DB_PASSWORD=aaaaaaaaaaaa','secret: "abcdefghijklmnop"',
 'secret: "abcdefghijklmnopqrstuvwxyz"','password: "mylongpassword"','password: |\n  hunter2hunter2','Authorization: Basic dXNlcjpwYXNzd29yZA==',
 'DB_PASSWORD="hunter2"','"password":"Sup3rSecret"','password = \'Tr0ub4dor&3\'','SECRET=abcdef1234567890','api_key=AbCdEfGhIjKlMnOpQrStUvWx',
 'api_key=abcdefghijklmnopqrstuvwx','token=Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA==','AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
 'x="'+'A'*40+'"', 'POSTGRES_PASSWORD: example', 'password: Passw0rd', 'passphrase = "correct horse"']

