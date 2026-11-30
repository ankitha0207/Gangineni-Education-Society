import os
import psycopg2
from dotenv import load_dotenv

# Load environment variables from .env
load_dotenv()

# Read Neon connection string
DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    print("DATABASE_URL not found. Check your .env file.")
else:
    try:
        conn = psycopg2.connect(DATABASE_URL)
        cursor = conn.cursor()

        cursor.execute("SELECT version();")
        result = cursor.fetchone()

        print("SUCCESS: Neon database connected!")
        print(result[0])

        cursor.close()
        conn.close()

    except Exception as e:
        print("Connection error:", e)