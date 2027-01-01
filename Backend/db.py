import logging
import os
import sqlite3 as driver
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from dotenv import load_dotenv
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError
from passlib.context import CryptContext
from pydantic import BaseModel

import classes
import funcs
import stats

# Basemodel


class Student(BaseModel):

    name: str
    email: str
    password: str
    id: Optional[int] = -1


load_dotenv()
logging.getLogger("passlib").setLevel(logging.ERROR)

SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"
DATABASE_URL = "db/users.db"
ACCESS_TOKEN_EXPIRE_MINUTES = 2880  # 2 Days

# 10 rounds hashes about four times faster than 12. The cap marks older
# 12-round hashes as due an upgrade at the next login.
pwd_context = CryptContext(
    schemes=["bcrypt"], deprecated="auto", bcrypt__rounds=10, bcrypt__max_rounds=10
)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")
# BIG VOLATILE ARRAY that stores all of the currently used notes by a user based on a token.
current_notes = []

# JWT functions


def hash_password(password):
    return pwd_context.hash(password)


def verify_password(unhashed, hashed):

    return pwd_context.verify(unhashed, hashed)


def _execute(query, values=(), fetch: bool = False):
    """Run one statement, returning its rows when fetch is set.

    sqlite raises driver.Error. The previous handler caught
    classes.GenericException, which sqlite never raises, so the rollback was
    unreachable. Errors still propagate to the caller as before, but the
    transaction is now actually rolled back and logged first, and the
    connection is always closed - one was leaked per call.
    """
    database = driver.connect(DATABASE_URL)
    try:

        cursor = database.cursor()
        cursor.execute(query, values)
        if fetch:
            return cursor.fetchall()

        database.commit()
        return None
    except driver.Error:

        database.rollback()
        logging.exception("Database error running: %s", query)
        raise
    finally:

        database.close()


def cursor_func(function, fetch: bool = False, values=()):

    return _execute(function, values, fetch)


def cursor_func_with_values(function, values,  fetch: bool = False):

    return _execute(function, values, fetch)


def create_tables():

    cursor_func(
        "CREATE TABLE IF NOT EXISTS STUDENTS (name TEXT, email TEXT, password TEXT, id INTEGER);",
        False,
    )
    cursor_func(
        "CREATE TABLE IF NOT EXISTS NOTES "
        + "(fileID INTEGER, fileName TEXT, ownerEmail TEXT, sectionName TEXT);",
        False,
    )


# Student Functions


def get_last_id_students():
    # MAX rather than the last row: rows are not ordered by id, and deleting
    # the newest user made the next signup reuse their id.
    rows = cursor_func("SELECT MAX(id) FROM STUDENTS", True)
    if rows and rows[0][0] is not None:

        return rows[0][0]
    return -1


# "Alice@x.com " and "alice@x.com" are one person. Only used for comparing
# and for storing new signups, so older rows keep the email their notes use.
def normalise_email(email: str) -> str:

    return email.strip().lower()


# CRUD Functions
# Create


def create_user(student: Student):

    if get_user_by_email(student.email) != "":  # Checks if the user already exists

        return "User with this email already exists, please login instead"

    uid = get_last_id_students() + 1
    cursor_func_with_values(
        "INSERT INTO STUDENTS (name, email, password, id) VALUES (?, ?, ?, ?);",
        (student.name, normalise_email(student.email),
         hash_password(student.password), uid),
        False,
    )
    stats.record("users_signed_up")
    return "New user created, please login with your account"


# Used within the program when a student with the email
# is not found and we want to create an account,
# this simplifies the login process for the user
def create_student_with_token(student: Student):
    # Callers check first, but this must never add a second account for an email
    if get_user_by_email(student.email) != "":

        return None

    uid = get_last_id_students() + 1
    email = normalise_email(student.email)
    cursor_func_with_values(
        "INSERT INTO STUDENTS (name, email, password, id) VALUES (?, ?, ?, ?);",
        (student.name, email, hash_password(student.password), uid),
        False,
    )
    stats.record("users_signed_up")
    student = Student(
        name=student.name, email=email, password=student.password, id=uid
    )
    token = get_user_token(student)
    return token


def get_all_students():

    raw_students = cursor_func("SELECT * FROM STUDENTS", True)
    studnet_arr = []
    for i in raw_students:

        studnet_arr.append(
            Student(name=i[0], email=i[1], password=i[2], id=i[3]))

    return studnet_arr


def get_user_by_id(uid):

    students = get_all_students()
    for student in students:

        if student.id == uid:

            return student

    return "-1"


def get_user_by_name(name):

    students = get_all_students()
    for student in students:

        if student.name == name:

            return student

    return ""


# Matches Python's strip(), which SQLite's plain TRIM does not
SQL_WHITESPACE = " \t\n\r\x0b\x0c"
STUDENT_COLUMNS = "name, email, password, id"


def _students_from_rows(rows):

    return [Student(name=i[0], email=i[1], password=i[2], id=i[3]) for i in rows]


# Accounts for an email, exact matches first, without loading every student
def get_students_by_email(email):

    # SQLite only lowercases ASCII, so other emails take the slow path
    if not email.isascii():

        students = get_all_students()
        exact = [s for s in students if s.email == email]
        similar = [s for s in students if s.email != email
                   and normalise_email(s.email) == normalise_email(email)]
        return exact + similar

    exact = cursor_func_with_values(
        f"SELECT {STUDENT_COLUMNS} FROM STUDENTS WHERE email=? ORDER BY rowid",
        (email,), True)
    similar = cursor_func_with_values(
        f"SELECT {STUDENT_COLUMNS} FROM STUDENTS WHERE email!=? "
        "AND LOWER(TRIM(email, ?))=? ORDER BY rowid",
        (email, SQL_WHITESPACE, normalise_email(email)), True)
    return _students_from_rows(exact + similar)


def get_user_by_email(email):

    # Exact first: some older accounts differ only by case
    students = get_students_by_email(email)
    return students[0] if students else ""


def does_student_exist(student: Student):

    students = get_all_students()
    if student in students:

        return 1

    return 0


def check_student_login(email: str, password: str):

    # Exact first, so case-only duplicates each reach their own account
    for student in get_students_by_email(email):
        valid, new_hash = pwd_context.verify_and_update(
            password, student.password)
        if valid:

            # Older, slower hashes are swapped for a faster one here
            if new_hash:

                cursor_func_with_values(
                    "UPDATE STUDENTS SET password=? WHERE email=? AND password=?",
                    (new_hash, student.email, student.password))
            # Create JWT Token
            token = get_user_token(student)
            return token

    return 0


# Update


def change_name(email, name):

    cursor_func_with_values(
        "UPDATE STUDENTS SET name=? WHERE email=?", (name, email))


def change_email(email_old, email_new):

    cursor_func_with_values(
        "UPDATE STUDENTS SET email=? WHERE email=?", (email_new, email_old))


def change_pwd(email, pwd):

    cursor_func_with_values(
        "UPDATE STUDENTS SET password=? WHERE email=?", (hash_password(pwd), email)
    )


def edit_user(new_name, email, old_pwd: str, new_pwd: str):

    if check_student_login(email, old_pwd) != 0:

        if new_name != "":

            change_name(email, new_name)
        if new_pwd != "":

            change_pwd(email, new_pwd)
        return 1

    return 0


# Delete


# Matched on id and email together: ids can be reused or shared by older
# accounts, so an id alone could reach somebody else's account.
def delete_user_id(uid, email):

    try:
        delete_all_notes_by_user_id(uid, email)
        cursor_func_with_values(
            "DELETE FROM STUDENTS WHERE id=? AND email=?", (uid, email), False)
    except (driver.Error, OSError):
        logging.exception("Error deleting user %s", uid)
        return "Error deleting user"
    return "Successfully deleted user"


def delete_user_email(email):

    cursor_func_with_values(
        "DELETE FROM STUDENTS WHERE email=?;", (email,), False)


# JWT Functions
# Creates a user token from a student Basemodel
# with an expiry time of 1 week
# (check const ACCESS_TOKEN_EXPIRE_MINUTES)
def get_user_token(student: Student):

    to_encode = {
        "details": {"name": student.name, "email": student.email, "id": student.id},
        "expiry": str(
            datetime.now(timezone.utc) +
            timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        ),
    }

    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


# Retrieves the payload from a given token


def get_student_from_token(token):

    payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    expiry = payload.get("expiry")
    if datetime.now(timezone.utc) >= datetime.fromisoformat(expiry):

        return "Token Expired"
    return payload.get("details")


# Validates the user's token and returns the details if it is.


def validate_student(token):
    try:
        res = get_student_from_token(token)
        if res == "Token Expired":

            return False

        stats.record_active(res["id"])
        # Returns details in the form of a list
        return [res["name"], res["email"], res["id"]]

    # If the token is invalid or cannot be decoded, return False
    except InvalidTokenError:

        return False


# Notes functions
# CRUD Functions for notes
# Add notes to the database
def add_notes(token, file_name, file_id, section_name):
    query = ("INSERT INTO NOTES (fileID, fileName, ownerEmail, sectionName) "
             "VALUES (?, ?, ?, ?);")

    values = (
        int(file_id),
        file_name,
        get_student_from_token(token)["email"],
        section_name,
    )

    cursor_func_with_values(
        query,
        values,
        False,
    )


# Get all notes from an email


def get_notes_by_email(owner_email: str):

    return cursor_func_with_values(
        "SELECT * FROM NOTES WHERE ownerEmail=?", (owner_email,), True)


# Get notes by noteID


def get_note_by_id(note_id: int) -> classes.Notes:
    notes = cursor_func_with_values(
        "SELECT * FROM NOTES WHERE fileID=?", (note_id,), True)
    if notes == []:

        return classes.Notes(
            fileID=-1, fileName="-1.txt", ownerEmail="", sectionName=""
        )
    notes = notes[0]
    return classes.Notes(
        fileID=int(notes[0]),
        fileName=notes[1],
        ownerEmail=notes[2],
        sectionName=notes[3],
    )


# Get current notes by token


def get_current_notes_by_token(token):
    # Gets the note that is currently being used by a user based on their token
    for (i) in (current_notes):
        if i[0] == token:

            # A fileID can be reused after a delete, so only hand it back
            # while it still belongs to whoever holds this token
            return get_owned_note_id(token, i[1])

    return -1


# The fileID if this token's account owns it, otherwise -1
def get_owned_note_id(token: str, file_id: int):

    student = validate_student(token)
    # SQLite integers are 64-bit, so a bigger id can't be a note
    if not student or not 0 <= int(file_id) < 2 ** 63:

        return -1

    res = cursor_func_with_values(
        "SELECT fileID FROM NOTES WHERE fileID=? AND ownerEmail=?;",
        (int(file_id), student[1]),
        True,
    )
    return int(res[0][0]) if res else -1


# Drops every session's selection of a deleted note, not just the deleter's
def unselect_note_everywhere(fid: int):

    for current_note in current_notes:
        if current_note[1] == fid:

            current_note[1] = -1


# Get the noteID based on the token and the note's name


def get_note_id_by_note_name(token: str, note_name: str):

    email = validate_student(token)[1]
    res = cursor_func_with_values(
        "SELECT * FROM NOTES WHERE ownerEmail=? AND fileName=?;",
        (email, note_name),
        True,
    )

    if len(res) != 0:

        return int(res[0][0])

    return -1


# Change currently examined notes
# Names can repeat, so the fileID is used when the client sends one
def change_current_notes(token: str, note_name: str, file_id: int = -1):
    if file_id >= 0:

        new_note_id = get_owned_note_id(token, file_id)
    else:

        new_note_id = get_note_id_by_note_name(token, note_name)
    found = False
    for current_note in current_notes:

        if current_note[0] == token:

            current_note[1] = new_note_id
            found = True
            return 1

    if (
        not found
    ):  # Add to array incase the user's notes are not in the volatile array for some odd reason

        current_notes.append([token, new_note_id])

    return 0


# Delete all notes for a specific user


def delete_all_notes_by_user_id(nid: int, email: str):
    res = cursor_func_with_values(
        "SELECT fileID FROM NOTES WHERE ownerEmail="
        "(SELECT email FROM STUDENTS WHERE id=? AND email=?)",
        (nid, email),
        True,
    )
    for ids in res:
        delete_notes_by_id(int(ids[0]))


# Delete notes by ID pass


def delete_notes_by_id(fid: int):
    # Delete the actual file with the id
    try:
        cursor_func_with_values(
            "DELETE FROM NOTES WHERE fileID=?", (fid,), False)
        unselect_note_everywhere(fid)
        file_path = os.path.join("card_decks", str(fid) + ".json")
        if os.path.exists(file_path):

            os.remove(file_path)
        funcs.delete_progress(fid)
        with funcs.CACHED_QUESTIONS_LOCK:
            for i, curr_qs in enumerate(funcs.CACHED_QUESTIONS):

                if curr_qs[0] == fid:

                    funcs.CACHED_QUESTIONS.pop(i)
                    break
        os.remove(f"Data/{fid}.pdf")

    except FileNotFoundError:
        logging.error("File with ID %s does not exist.", fid)


# Delete a user's notes by the name & user token


# Names can repeat, so the fileID is used when the client sends one
def delete_note_by_name(note_name: str, token: str, file_id: int = -1):

    email = validate_student(token)[1]
    if file_id >= 0:

        fid = get_owned_note_id(token, file_id)
    else:

        fid = get_note_id_by_note_name(token, note_name)

    if fid == -1:
        return "Note not found"

    cursor_func_with_values(
        "DELETE FROM NOTES WHERE fileID=? AND ownerEmail=?", (fid, email), False)
    unselect_note_everywhere(fid)
    file_path = os.path.join("card_decks", str(fid) + ".json")
    if os.path.exists(file_path):

        os.remove(file_path)
    funcs.delete_progress(fid)
    with funcs.CACHED_QUESTIONS_LOCK:
        for i, curr_qs in enumerate(funcs.CACHED_QUESTIONS):

            if curr_qs[0] == fid:

                funcs.CACHED_QUESTIONS.pop(i)
                break
    try:
        os.remove(f"Data/{fid}.pdf")
    except FileNotFoundError:
        logging.error("File with ID %s does not exist.", fid)
    return "Note deleted successfully"


# Get Last note ID:
def get_last_note_id():

    rows = cursor_func("SELECT MAX(fileID) FROM NOTES", True)
    if rows and rows[0][0] is not None:

        return rows[0][0]
    return -1


# Highest fileID handed out since the server started
_last_issued_id = -1  # pylint: disable=invalid-name


# Never repeats an ID, as work still running for a deleted note would land
# in whichever note took its number. Leftover files count for the same reason.
def next_note_id():

    global _last_issued_id  # pylint: disable=global-statement
    used = [_last_issued_id, get_last_note_id()]
    for folder in ("Data", "card_decks", "progress"):

        if os.path.isdir(folder):

            stems = (name.split(".")[0] for name in os.listdir(folder))
            used += [int(stem) for stem in stems if stem.isdecimal()]
    _last_issued_id = max(used) + 1
    return _last_issued_id


# A token outlives its account, so uploads check the account is still there
def account_exists(email: str, uid: int) -> bool:

    return bool(cursor_func_with_values(
        "SELECT 1 FROM STUDENTS WHERE email=? AND id=?", (email, uid), True))


# Get all the notes in an acceptable tree fashion for a specific user
def get_all_notes_tree(owner_email: str):
    sections = get_notes_by_email(owner_email)  # Fetch notes by email

    # Group sections by their names
    grouped_sections = {}
    for section in sections:
        section_name = section[3]  # Section name
        if section_name not in grouped_sections:
            grouped_sections[section_name] = []
        grouped_sections[section_name].append(section)

    # Build the tree structure
    tree_structure = []
    for section_name, notes in grouped_sections.items():
        tree_structure.append(
            {
                "name": section_name,
                # Add notes as children
                # The id tells apart notes that share a name
                "children": [{"name": note[1], "id": note[0]} for note in notes],
            }
        )

    return tree_structure

# Resets the notes that are currently selected to -1 to avoid unwarranted errors


def reset_selected_note_by_token(token):

    for (i) in (current_notes):
        if i[0] == token:

            i[1] = -1
