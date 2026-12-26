from typing import Annotated

from pydantic import AfterValidator, BaseModel


# bcrypt can't hash a password containing a NUL character
def _no_nul(value: str) -> str:

    if "\0" in value:

        raise ValueError("Passwords can't contain a NUL character")
    return value


Password = Annotated[str, AfterValidator(_no_nul)]


class PastExchange(BaseModel):

    question: str
    answer: str


class PostCustomPromptModel(BaseModel):

    customPrompt: str
    # Optional so pages opened before an update keep working
    history: list[PastExchange] = []


class PostCheckAnswersModel(BaseModel):

    question: str = ""
    answer: str = ""


class PostStudentModel(BaseModel):

    name: str
    email: str
    password: Password


class PostLoginCheckStudentModel(BaseModel):
    name: str
    email: str
    password: Password


class EditUserModel(BaseModel):

    newName: str = ""
    # Accepted for backwards compatibility with the existing client, but
    # ignored: the server edits whichever account the token identifies.
    email: str = ""
    oldPassword: Password
    newPassword: Password = ""


class Notes(BaseModel):

    fileID: int
    fileName: str
    ownerEmail: str
    sectionName: str


class PostChangeNotes(BaseModel):

    newNoteName: str = ""
    # Optional so older app builds that only send the name keep working
    fileID: int = -1


class PostDeleteNoteModel(BaseModel):

    noteName: str = ""
    fileID: int = -1


class PostFlashcardProgressModel(BaseModel):

    known: list[str] = []


class GetExportModel(BaseModel):

    type: int = 2


class GenericException(Exception):

    pass
