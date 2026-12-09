"""Pure rules shared by the staged selection service and its tests."""


def split_capacity(total):
    if type(total) is not int or not 1 <= total <= 498:
        raise ValueError("Invalid frozen tester capacity")
    return total - total // 2, total // 2


def valid_answer(questions, question_id, value):
    return (type(question_id) is int and isinstance(value, str)
            and any(q['question_id'] == question_id and any(o['value'] == value for o in q['options'])
                    for q in questions))


def complete_answers(questions, answers):
    return (isinstance(answers, dict) and len(questions) == 6
            and set(answers) == {str(q['question_id']) for q in questions}
            and all(isinstance(entry, dict) and valid_answer(questions, int(qid), entry.get('value'))
                    for qid, entry in answers.items()))
