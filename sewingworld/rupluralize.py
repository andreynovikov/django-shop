def rupluralize(value, endings):
    """
    The Russian form of a word for the count: endings are its forms for 1, 2 and 5, comma-separated, in that order, so
    that rupluralize(21, 'бонус,бонуса,бонусов') is 'бонус'
    """
    endings = endings.split(',')
    value = int(value)
    if value % 100 in (11, 12, 13, 14):
        return endings[2]
    if value % 10 == 1:
        return endings[0]
    if value % 10 in (2, 3, 4):
        return endings[1]
    return endings[2]
