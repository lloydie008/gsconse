
#!/usr/bin/env python3
"""
Migration script to add min_score and max_score columns to category table
"""

import os
import psycopg2
from urllib.parse import urlparse

def migrate_database():
    """Add min_score and max_score columns to category table"""
    
    # Get database URL from environment
    database_url = os.environ.get('DATABASE_URL')
    if not database_url:
        print("DATABASE_URL environment variable not found")
        return
    
    try:
        # Parse database URL
        url = urlparse(database_url)
        
        # Connect to PostgreSQL
        conn = psycopg2.connect(
            host=url.hostname,
            port=url.port,
            database=url.path[1:],  # Remove leading slash
            user=url.username,
            password=url.password
        )
        
        cursor = conn.cursor()
        
        # Check if columns already exist
        cursor.execute("""
            SELECT column_name 
            FROM information_schema.columns 
            WHERE table_name = 'category'
        """)
        columns = [row[0] for row in cursor.fetchall()]
        
        print(f"Current category table columns: {columns}")
        
        # Add min_score column if it doesn't exist
        if 'min_score' not in columns:
            print("Adding min_score column...")
            cursor.execute("ALTER TABLE category ADD COLUMN min_score REAL")
            print("min_score column added successfully")
        else:
            print("min_score column already exists")
        
        # Add max_score column if it doesn't exist
        if 'max_score' not in columns:
            print("Adding max_score column...")
            cursor.execute("ALTER TABLE category ADD COLUMN max_score REAL")
            print("max_score column added successfully")
        else:
            print("max_score column already exists")
        
        conn.commit()
        print("Database migration completed successfully!")
        
    except Exception as e:
        print(f"Migration failed: {e}")
        if conn:
            conn.rollback()
    finally:
        if conn:
            conn.close()

if __name__ == '__main__':
    migrate_database()
